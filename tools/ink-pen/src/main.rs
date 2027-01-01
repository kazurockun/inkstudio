// SPDX-License-Identifier: GPL-3.0-only
// Local pressure-aware paint adapter, using the real InkStudio software renderer.
use ink_engine::io::{encode_rgba8_to_png, serialize_ink_document};
use ink_engine::{
    CameraState, CanvasColorMode, CanvasDimensions, EngineCommand, EngineConfig, EngineEvent,
    EngineHandle, FlattenOptions, GpuInitPreferences, InputProducers, LayerNodeMeta,
    MemoryBudgetConfig,
    NativeBrushConfig, NativeInputSample, RectI32, SurfaceTarget, ViewportRect,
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
        /// Natural pen taper at stroke ends (default). `false` keeps the
        /// full width to the ends, for uniform lines and dots; note the
        /// width at pressure 0 also grows (about 16px at size 60, vs 6px).
        #[serde(default = "yes")]
        taper: bool,
    },
    Stroke {
        points: Vec<[f32; 3]>,
        /// "reject" (default): any sample outside the canvas rejects the
        /// whole stroke. "clamp": finite out-of-canvas coordinates are
        /// pulled onto the canvas edge and counted in the result.
        /// NaN/infinite/extreme values are rejected in both modes.
        #[serde(default = "reject")]
        bounds: String,
    },
    Layer {
        name: String,
    },
    Undo,
    Status,
    Preview {
        name: String,
        /// Optional cap on the longer output side (aspect preserved),
        /// applied after `region` cropping.
        #[serde(default)]
        max_dim: Option<u32>,
        /// Optional document-space crop [x, y, width, height]; must lie
        /// fully inside the canvas.
        #[serde(default)]
        region: Option<[i64; 4]>,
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
fn yes() -> bool {
    true
}
fn reject() -> String {
    "reject".into()
}
/// Compatibility version of the JSONL protocol. Bump only on breaking
/// changes; additive features are announced via `capabilities` in status.
const PROTOCOL_COMPAT: u32 = 1;
const CAPABILITIES: &[&str] = &[
    "stroke.committed",
    "stroke.bounds-clamp",
    "stroke.outcome",
    "brush.taper",
    "preview.max_dim",
    "preview.region",
    "status.protocol",
    "status.revision",
    "status.metrics",
];
fn peak_rss_kib() -> Option<u64> {
    let s = fs::read_to_string("/proc/self/status").ok()?;
    s.lines()
        .find_map(|l| l.strip_prefix("VmHWM:"))
        .and_then(|v| v.split_whitespace().next())
        .and_then(|v| v.parse().ok())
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
    stroke_token: u32,
    broken: bool,
    /// Canvas revision: bumped by every state-changing op (committed
    /// stroke, layer create/select, undo). Preview reports the revision
    /// it rendered so clients can tell which state an image shows.
    revision: u64,
    started: Instant,
    commands: u64,
    strokes_noop: u64,
    strokes_unknown: u64,
    clamped_points: u64,
    previews: u64,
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
                // Engine clamps history to 10..=200; take the maximum so
                // long drawings stay undoable (layer creation counts too).
                memory_budget: MemoryBudgetConfig {
                    max_history_steps: 200,
                    ..Default::default()
                },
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
            stroke_token: 0,
            broken: false,
            revision: 0,
            started: Instant::now(),
            commands: 0,
            strokes_noop: 0,
            strokes_unknown: 0,
            clamped_points: 0,
            previews: 0,
        };
        s.brush("#202533", 5., "pen", 1., true)?;
        s.h.render_document_flattened(
            None,
            FlattenOptions {
                max_dim: Some(16),
                ..Default::default()
            },
        )?;
        Ok(s)
    }
    fn brush(&self, c: &str, size: f32, tool: &str, opacity: f32, taper: bool) -> R<()> {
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
        // <=0.25 enables the engine's natural taper (pen/soft ends and
        // dots shrink far below `size`); 0.26 disables it. Default keeps
        // the historical 0.08 so old command logs reproduce identically.
        b.min_size_factor = if taper { 0.08 } else { 0.26 };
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
    /// Draw one stroke. Returns (outcome, clamped_points) where outcome is
    /// "committed" (history entry made), "noop" (confirmed no change,
    /// e.g. erasing an already-empty layer), or "unknown" (no confirmation
    /// within the deadline; the stroke may still land, so callers must
    /// not blindly resend it).
    fn stroke(&mut self, pts_in: &[[f32; 3]], bounds: &str) -> R<(&'static str, usize)> {
        if pts_in.is_empty() || pts_in.len() > 2048 {
            return Err("stroke: 1..2048 samples".into());
        }
        if !matches!(bounds, "reject" | "clamp") {
            return Err("bounds must be \"reject\" or \"clamp\"".into());
        }
        let (max_x, max_y) = ((self.w - 1) as f32, (self.y - 1) as f32);
        let mut clamped = 0usize;
        let mut owned: Vec<[f32; 3]>;
        let pts: &[[f32; 3]] = if bounds == "clamp" {
            owned = Vec::with_capacity(pts_in.len());
            for &[x, y, p] in pts_in {
                if !x.is_finite() || !y.is_finite() || x.abs() > 1e6 || y.abs() > 1e6 {
                    return Err("coordinates must be finite".into());
                }
                if !(0.0..=1.).contains(&p) {
                    return Err("pressure outside 0..1".into());
                }
                let (cx, cy) = (x.clamp(0., max_x), y.clamp(0., max_y));
                if cx != x || cy != y {
                    clamped += 1;
                }
                owned.push([cx, cy, p]);
            }
            &owned
        } else {
            for &[x, y, p] in pts_in {
                if !(0.0..self.w as f32).contains(&x)
                    || !(0.0..self.y as f32).contains(&y)
                    || !(0.0..=1.).contains(&p)
                {
                    return Err("coordinates outside canvas or pressure outside 0..1".into());
                }
            }
            pts_in
        };
        self.clamped_points += clamped as u64;
        self.t = self.t.max(ink_engine::clock::now_ms());
        self.stroke_token = self.stroke_token % 1_000_000 + 1;
        let token = self.stroke_token as f32 * 1e-7;
        let mut samples = Vec::new();
        for (i, &[x, y, p]) in pts.iter().chain(pts.last()).enumerate() {
            let up = i == pts.len();
            self.t += 2.;
            samples.push(NativeInputSample {
                phys_x: x,
                phys_y: y,
                pressure: if up { token } else { p },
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
        // The pen-up sample carries a token unique to this stroke. Its
        // PointerStat is emitted after any commit event of the same stroke,
        // so seeing the token first means the stroke changed nothing.
        let d = Instant::now() + Duration::from_secs(120);
        while Instant::now() < d {
            match self.h.events().recv_timeout(Duration::from_millis(15)) {
                Ok(EngineEvent::StrokeCommitted { .. } | EngineEvent::HistoryChanged { .. }) => {
                    self.num += 1;
                    self.revision += 1;
                    return Ok(("committed", clamped));
                }
                Ok(EngineEvent::PointerStat { pressure, .. }) if pressure == token => {
                    self.strokes_noop += 1;
                    return Ok(("noop", clamped));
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
        eprintln!("warning: stroke not confirmed within 120 seconds; outcome unknown");
        self.strokes_unknown += 1;
        Ok(("unknown", clamped))
    }
    fn status(&self) -> Value {
        let docs = self.h.documents();
        let m = docs.read();
        let d = m.active_document().unwrap();
        json!({"backend":self.h.diagnostics().backend,"width":self.w,"height":self.y,"committed_strokes":self.num,"layers":d.layers.iter().map(|l|&l.meta.name).collect::<Vec<_>>(),"active_layer":d.active_layer().map(|l|&l.meta.name),"can_undo":d.history.snapshot().can_undo,
        "revision":self.revision,
        "protocol":{"compat":PROTOCOL_COMPAT,"inkpen_version":env!("CARGO_PKG_VERSION"),"capabilities":CAPABILITIES},
        "metrics":{"commands":self.commands,"strokes_committed":self.num,"strokes_noop":self.strokes_noop,"strokes_unknown":self.strokes_unknown,"clamped_points":self.clamped_points,"previews":self.previews,"uptime_ms":self.started.elapsed().as_millis() as u64,"peak_rss_kib":peak_rss_kib()}})
    }
    fn act(&mut self, c: C, root: &Path) -> R<Value> {
        if self.broken {
            return Err("interrupted session; restart".into());
        }
        self.commands += 1;
        match c {
            C::New { .. } => return Err("already open: use a fresh process".into()),
            C::Status => return Ok(self.status()),
            C::Brush {
                color,
                size,
                tool,
                opacity,
                taper,
            } => self.brush(&color, size, &tool, opacity, taper)?,
            C::Stroke { points, bounds } => {
                let (outcome, clamped) = self.stroke(&points, &bounds)?;
                return Ok(json!({
                    "committed": outcome == "committed",
                    "changed": outcome == "committed",
                    "outcome": outcome,
                    "clamped": clamped,
                    "revision": self.revision,
                }));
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
                self.revision += 1;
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
                // Undo can move the active layer (e.g. undoing a layer
                // creation); report where drawing will land now.
                let active_layer = d.active_layer().map(|l| l.meta.name.clone());
                let can_undo = d.history.snapshot().can_undo;
                drop(m);
                self.revision += 1;
                self.h.send_command(EngineCommand::SyncActiveDocument);
                return Ok(json!({"active_layer": active_layer,
                    "can_undo": can_undo, "revision": self.revision}));
            }
            C::Preview {
                name,
                max_dim,
                region,
            } => {
                if let Some(m) = max_dim {
                    if !(16..=2048).contains(&m) {
                        return Err("max_dim must be 16..2048".into());
                    }
                }
                let region_rect = match region {
                    Some([x, y, w, h]) => {
                        if x < 0
                            || y < 0
                            || w < 1
                            || h < 1
                            || x + w > self.w as i64
                            || y + h > self.y as i64
                        {
                            return Err(
                                "region [x,y,w,h] must lie fully inside the canvas".into()
                            );
                        }
                        Some(RectI32 {
                            x: x as i32,
                            y: y as i32,
                            width: w as u32,
                            height: h as u32,
                        })
                    }
                    None => None,
                };
                // Engine order: crop to region first, then cap the longer
                // side at max_dim (aspect preserved, never upscales).
                let (w, h, rgba) = self.h.render_document_flattened(
                    None,
                    FlattenOptions {
                        max_dim,
                        region: region_rect,
                        ..Default::default()
                    },
                )?;
                let b = encode_rgba8_to_png(w, h, &rgba)?;
                output(root, &name, ".png")?
                    .write_all(&b)
                    .map_err(|e| e.to_string())?;
                self.previews += 1;
                return Ok(json!({"name":name,"width":w,"height":h,"bytes":b.len(),
                    "max_dim":max_dim,"region":region,"revision":self.revision}));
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
    if !(1..=2).contains(&args.len()) || args[0] == "--help" || args[0] == "-h" {
        eprintln!("Usage: ink-pen OUTPUT_DIRECTORY [COMMANDS.jsonl]  (commands read from stdin when no file is given; the file form works in PowerShell, which has no '<' redirection). Commands: new, brush, stroke, layer, undo, status, preview, save.");
        return Ok(args.len() == 1);
    }
    let root = PathBuf::from(&args[0]);
    fs::create_dir_all(&root).map_err(|e| e.to_string())?;
    let (mut session, mut ok) = (None::<S>, true);
    let mut rd: Box<dyn BufRead> = match args.get(1) {
        Some(path) => Box::new(io::BufReader::new(
            fs::File::open(path).map_err(|e| e.to_string())?,
        )),
        None => Box::new(io::BufReader::new(io::stdin())),
    };
    let mut wr = io::stdout().lock();
    let mut line = Vec::new();
    loop {
        line.clear();
        let n = (&mut *rd)
            .take(262145)
            .read_until(b'\n', &mut line)
            .map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        if n > 262144 {
            // Skip the rest of the line and keep the drawing alive.
            while line.last() != Some(&b'\n') {
                line.clear();
                let more = (&mut *rd)
                    .take(262144)
                    .read_until(b'\n', &mut line)
                    .map_err(|e| e.to_string())?;
                if more == 0 {
                    break;
                }
            }
            ok = false;
            writeln!(wr, "{}", json!({"ok":false,"error":"command line exceeds 256 KiB"}))
                .and_then(|_| wr.flush())
                .map_err(|e| e.to_string())?;
            continue;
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
