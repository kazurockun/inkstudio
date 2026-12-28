// SPDX-License-Identifier: GPL-3.0-only
// Local pressure-aware paint adapter, using the real InkStudio software renderer.
use ink_engine::io::{encode_rgba8_to_png, serialize_ink_document};
use ink_engine::{
    CameraState, CanvasColorMode, CanvasDimensions, EngineCommand, EngineConfig, EngineEvent,
    EngineHandle, FlattenOptions, GpuInitPreferences, InputProducers, LayerNodeMeta,
    NativeBrushConfig, NativeInputSample, SurfaceTarget, ViewportRect,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    env, fs,
    io::{self, BufRead, Read, Write},
    path::{Path, PathBuf},
    time::{Duration, Instant},
};
type R<T> = Result<T, String>;
#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "lowercase", deny_unknown_fields)]
enum C {
    New {
        width: u32,
        height: u32,
        #[serde(default = "white")]
        background: String,
    },
    Brush {
        color: String,
        size: f32,
        #[serde(default = "pen")]
        tool: String,
        #[serde(default = "one")]
        opacity: f32,
    },
    Stroke {
        points: Vec<[f32; 3]>,
    },
    Layer {
        name: String,
    },
    Undo,
    Status,
    Preview {
        name: String,
    },
    Save {
        name: String,
    },
}
fn white() -> String {
    "#ffffff".into()
}
fn pen() -> String {
    "pen".into()
}
fn one() -> f32 {
    1.
}
fn rgb(s: &str) -> R<[f32; 3]> {
    let b = s.as_bytes();
    if b.len() != 7 || b[0] != b'#' || !b[1..].iter().all(u8::is_ascii_hexdigit) {
        return Err("expected #RRGGBB".into());
    }
    Ok([1, 3, 5].map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap() as f32 / 255.))
}
fn output(root: &Path, n: &str, ext: &str) -> R<fs::File> {
    if n.len() > 100
        || n.starts_with('.')
        || !n.ends_with(ext)
        || !n
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.'))
    {
        return Err(format!("expected plain ASCII filename ending {ext}"));
    }
    fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .open(root.join(n))
        .map_err(|e| e.to_string())
}
struct S {
    h: EngineHandle,
    p: InputProducers,
    w: u32,
    y: u32,
    t: f64,
    num: usize,
    serial: usize,
    broken: bool,
}
impl Drop for S {
    fn drop(&mut self) {
        self.h.shutdown();
    }
}
impl S {
    fn new(w: u32, y: u32, bg: &str) -> R<Self> {
        if !(16..=2048).contains(&w) || !(16..=2048).contains(&y) {
            return Err("size must be 16..2048".into());
        }
        rgb(bg)?;
        let (h, p) = EngineHandle::spawn(
            SurfaceTarget::Headless {
                width: w,
                height: y,
            },
            EngineConfig {
                doc_width: w,
                doc_height: y,
                gpu_preferences: GpuInitPreferences {
                    force_cpu_renderer: true,
                    ..Default::default()
                },
                ..Default::default()
            },
        )
        .map_err(|e| e.to_string())?;
        h.documents().write().create_document(
            "ink-pen",
            "Ink Pen",
            CanvasDimensions {
                width: w,
                height: y,
                dpi: 96,
            },
            CanvasColorMode::Color,
            bg,
            60.,
        );
        h.send_command(EngineCommand::SyncActiveDocument);
        h.send_command(EngineCommand::SetVisible(true));
        h.send_command(EngineCommand::SetViewport(ViewportRect {
            x_px: 0,
            y_px: 0,
            width_px: w,
            height_px: y,
            dpr: 1.,
        }));
        h.send_command(EngineCommand::SetCamera(CameraState {
            pan_x: w as f32 / 2.,
            pan_y: y as f32 / 2.,
            zoom: 1.,
            rotation: 0.,
            flip_x: false,
            flip_y: false,
        }));
        let s = S {
            h,
            p,
            w,
            y,
            t: ink_engine::clock::now_ms(),
            num: 0,
            serial: 0,
            broken: false,
        };
        s.brush("#202533", 5., "pen", 1.)?;
        s.h.render_document_flattened(
            None,
            FlattenOptions {
                max_dim: Some(16),
                ..Default::default()
            },
        )?;
        Ok(s)
    }
    fn brush(&self, c: &str, size: f32, tool: &str, opacity: f32) -> R<()> {
        if !(0.5..=256.).contains(&size)
            || !(0.01..=1.).contains(&opacity)
            || !matches!(tool, "pen" | "soft" | "eraser" | "marker")
        {
            return Err(
                "invalid size (.5..256), opacity (.01..1), or tool (pen/soft/eraser/marker)".into(),
            );
        }
        let mut b = NativeBrushConfig::default();
        b.size = size;
        b.fg_color = rgb(c)?;
        b.opacity = opacity;
        b.flow = 1.;
        b.hardness = if tool == "soft" { 0.12 } else { 1. };
        b.use_pressure = tool != "marker"; // Constant-width round nib for architectural fills.
        b.min_size_factor = 0.08;
        b.spacing = 0.10;
        b.pressure_smoothing = 0.;
        b.stabilization = 0.;
        b.smoothing = false;
        b.post_correction = 0;
        b.is_eraser = tool == "eraser";
        self.h
            .send_command(EngineCommand::SetFullBrushConfig(Box::new(b)));
        Ok(())
    }
    /// Returns whether the engine committed the stroke to history. A stroke
    /// that changes nothing (e.g. erasing an already-empty layer) produces
    /// no history entry and no `StrokeCommitted` event; that is a normal
    /// no-op, not a broken session.
    fn stroke(&mut self, pts: &[[f32; 3]]) -> R<bool> {
        if pts.is_empty() || pts.len() > 2048 {
            return Err("stroke: 1..2048 samples".into());
        }
        for &[x, y, p] in pts {
            if !(0.0..self.w as f32).contains(&x)
                || !(0.0..self.y as f32).contains(&y)
                || !(0.0..=1.).contains(&p)
            {
                return Err("coordinates outside canvas or pressure outside 0..1".into());
            }
        }
        self.t = self.t.max(ink_engine::clock::now_ms());
        let mut samples = Vec::new();
        for (i, &[x, y, p]) in pts.iter().chain(pts.last()).enumerate() {
            let up = i == pts.len();
            self.t += 2.;
            samples.push(NativeInputSample {
                phys_x: x,
                phys_y: y,
                pressure: if up { 0. } else { p },
                tilt_x: 0.,
                tilt_y: 0.,
                twist: 0.,
                timestamp_ms: self.t,
                buttons: if up { 0 } else { 1 },
                phase: if up {
                    3
                } else if i == 0 {
                    1
                } else {
                    2
                },
                backend: 1,
            });
        }
        self.h.events().try_iter().for_each(drop);
        if self.p.wintab.push_batch(&samples) != samples.len() {
            self.broken = true;
            return Err("input queue filled; restart session".into());
        }
        // Completion signals, in queue order: a history-changing stroke emits
        // StrokeCommitted (or HistoryChanged) while the pen-up sample is
        // processed, before the throttled PointerStat for that pen-up is
        // flushed. So a PointerStat reporting pressure 0 at the pen-up point
        // with no commit event ahead of it means the stroke changed nothing.
        let [lx, ly, _] = *pts.last().unwrap();
        let d = Instant::now() + Duration::from_secs(5);
        while Instant::now() < d {
            match self.h.events().recv_timeout(Duration::from_millis(15)) {
                Ok(EngineEvent::StrokeCommitted { .. } | EngineEvent::HistoryChanged { .. }) => {
                    self.num += 1;
                    return Ok(true);
                }
                Ok(EngineEvent::PointerStat {
                    doc_x: Some(x),
                    doc_y: Some(y),
                    pressure,
                }) if pressure == 0.
                    && (x as f32 - lx).abs() <= 1.
                    && (y as f32 - ly).abs() <= 1. =>
                {
                    // Settle briefly in case a commit was deferred past the
                    // pen-up telemetry, then accept the stroke as a no-op.
                    let settle = Instant::now() + Duration::from_millis(50);
                    while Instant::now() < settle {
                        match self.h.events().recv_timeout(Duration::from_millis(10)) {
                            Ok(
                                EngineEvent::StrokeCommitted { .. }
                                | EngineEvent::HistoryChanged { .. },
                            ) => {
                                self.num += 1;
                                return Ok(true);
                            }
                            Ok(EngineEvent::EngineCrashed { message }) => {
                                self.broken = true;
                                return Err(format!("engine crashed: {message}"));
                            }
                            _ => {}
                        }
                    }
                    return Ok(false);
                }
                Ok(EngineEvent::EngineCrashed { message }) => {
                    self.broken = true;
                    return Err(format!("engine crashed: {message}"));
                }
                _ => {}
            }
        }
        // No commit and no pen-up telemetry within the deadline. The stroke
        // may still land late, but the drawing must stay reachable: warn and
        // carry on instead of bricking the session.
        eprintln!("warning: stroke not confirmed within 5 seconds; treating as no-op");
        Ok(false)
    }
    fn status(&self) -> Value {
        let docs = self.h.documents();
        let m = docs.read();
        let d = m.active_document().unwrap();
        json!({"backend":self.h.diagnostics().backend,"width":self.w,"height":self.y,"committed_strokes":self.num,"layers":d.layers.iter().map(|l|&l.meta.name).collect::<Vec<_>>(),"active_layer":d.active_layer().map(|l|&l.meta.name),"can_undo":d.history.snapshot().can_undo})
    }
    fn act(&mut self, c: C, root: &Path) -> R<Value> {
        if self.broken {
            return Err("interrupted session; restart".into());
        }
        match c {
            C::New { .. } => return Err("already open: use a fresh process".into()),
            C::Status => return Ok(self.status()),
            C::Brush {
                color,
                size,
                tool,
                opacity,
            } => self.brush(&color, size, &tool, opacity)?,
            C::Stroke { points } => {
                let committed = self.stroke(&points)?;
                return Ok(json!({"committed": committed}));
            }
            C::Layer { name } => {
                if name.trim().is_empty()
                    || name.chars().count() > 60
                    || name.chars().any(char::is_control)
                    || name == "Background"
                {
                    return Err("invalid/reserved layer name".into());
                }
                let docs = self.h.documents();
                let mut m = docs.write();
                let d = m.active_document_mut().ok_or("no document")?;
                if let Some(id) = d
                    .layers
                    .iter()
                    .find(|l| l.meta.name == name)
                    .map(|l| l.meta.id.clone())
                {
                    d.set_active_layer(Some(id));
                } else {
                    if d.layers.len() >= 50 {
                        return Err("too many layers".into());
                    }
                    self.serial += 1;
                    d.add_layer(
                        LayerNodeMeta::new_raster(format!("ai-{}", self.serial), name),
                        Some(0),
                        true,
                        true,
                    );
                }
                drop(m);
                self.h.send_command(EngineCommand::SyncActiveDocument);
            }
            C::Undo => {
                let docs = self.h.documents();
                let mut m = docs.write();
                let d = m.active_document_mut().ok_or("no document")?;
                if !d.history.snapshot().can_undo {
                    return Err("nothing to undo".into());
                }
                d.undo();
                drop(m);
                self.h.send_command(EngineCommand::SyncActiveDocument);
            }
            C::Preview { name } => {
                let (w, h, rgba) = self
                    .h
                    .render_document_flattened(None, FlattenOptions::default())?;
                let b = encode_rgba8_to_png(w, h, &rgba)?;
                output(root, &name, ".png")?
                    .write_all(&b)
                    .map_err(|e| e.to_string())?;
                return Ok(json!({"name":name,"width":w,"height":h,"bytes":b.len()}));
            }
            C::Save { name } => {
                let docs = self.h.documents();
                let m = docs.read();
                let d = m.active_document().ok_or("no document")?;
                let b = serialize_ink_document(d, 6, None)?.bytes;
                output(root, &name, ".ink")?
                    .write_all(&b)
                    .map_err(|e| e.to_string())?;
                return Ok(json!({"name":name,"bytes":b.len()}));
            }
        }
        Ok(json!({}))
    }
}
fn run() -> R<bool> {
    let args = env::args().skip(1).collect::<Vec<_>>();
    if args.len() != 1 || args[0] == "--help" || args[0] == "-h" {
        eprintln!("Usage: ink-pen OUTPUT_DIRECTORY < strokes.jsonl. Commands: new, brush, stroke, layer, undo, status, preview, save.");
        return Ok(args.len() == 1);
    }
    let root = PathBuf::from(&args[0]);
    fs::create_dir_all(&root).map_err(|e| e.to_string())?;
    let (mut session, mut ok) = (None::<S>, true);
    let stdin = io::stdin();
    let mut rd = stdin.lock();
    let mut wr = io::stdout().lock();
    let mut line = Vec::new();
    loop {
        line.clear();
        let n = (&mut rd)
            .take(262145)
            .read_until(b'\n', &mut line)
            .map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        if n > 262144 {
            return Err("command line exceeds 256 KiB".into());
        }
        if line.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        let r = serde_json::from_slice::<C>(&line)
            .map_err(|e| e.to_string())
            .and_then(|c| match (&mut session, c) {
                (
                    None,
                    C::New {
                        width,
                        height,
                        background,
                    },
                ) => {
                    let s = S::new(width, height, &background)?;
                    let v = s.status();
                    session = Some(s);
                    Ok(v)
                }
                (Some(s), cmd) => s.act(cmd, &root),
                _ => Err("send new first".into()),
            });
        let v = match r {
            Ok(val) => json!({"ok":true,"result":val}),
            Err(e) => {
                ok = false;
                json!({"ok":false,"error":e})
            }
        };
        writeln!(wr, "{v}")
            .and_then(|_| wr.flush())
            .map_err(|e| e.to_string())?;
    }
    Ok(ok)
}
fn main() {
    match run() {
        Ok(true) => {}
        Ok(false) => std::process::exit(2),
        Err(e) => {
            eprintln!("{e}");
            std::process::exit(2)
        }
    }
}
