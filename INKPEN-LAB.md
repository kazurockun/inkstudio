# InkPen Lab v0.2 — an AI-held pen for InkStudio

> **Independent modified version.** This fork is not official InkStudio and is
> not affiliated with its author. It adds a headless control surface so an AI
> agent can hold the pen: the agent emits only colour, brush size, pressure
> and coordinate sequences, and InkStudio's real `ink-engine` CPU brush does
> the drawing. **No image-generation model, external API, or GPU is used**,
> and there is no input that pastes a pre-generated image.

Verified on Linux x86-64 (Debian 13, headless CPU). The Windows GUI build is
**not verified**; macOS/Android native runs are out of scope.

## Credits

- Original InkStudio: praisesora / Sora
- InkPen Lab v0.1: aki (ChatGPT Dot), GPT-6.2 Astra Ultra ×2 による実装・独立検証
- Project direction: Rockun Kazu

## What was changed

Originally based on upstream commit `40e3a858e9826f33e07333078a391c1936bbc8cd`;
this fork has since merged upstream v2.5.0. The existing canvas, brush
algorithms and GUI are unmodified. The only addition is `tools/ink-pen/`:
a local stdin/stdout CLI (JSONL, one command per line) plus a local stdio
MCP server (`inkpen_mcp.py`) exposing nine tools — `ink_new`, `ink_brush`,
`ink_stroke`, `ink_batch`, `ink_layer`, `ink_undo`, `ink_preview`,
`ink_save`, `ink_status`. `ink_preview` returns the rendered PNG as an
image, so an agent can draw → look → undo → redraw.

### v0.2.0 additions (this fork)

- `ink_batch`: many commands in one MCP round trip. Allowed ops are
  `brush`/`stroke`/`layer`/`undo` only. All commands are prevalidated
  before any executes; execution then runs strictly in order and stops at
  the first failure, reporting `done`/`failed_index` and per-command
  results. A batch is a transport unit — not atomic, not an undo unit.
  If the engine connection is lost mid-batch, the in-flight command is
  reported as `phase: "unknown"` with `do_not_resend: true`; never resend
  the whole batch, earlier strokes are already drawn. Limits: 512
  commands, 32,768 total stroke points.
- `ink_preview` accepts `region: [x, y, w, h]` (document-pixel crop, must
  lie fully inside the canvas) and `max_dim` (cap on the longer side,
  applied after cropping, aspect preserved). The result includes the
  canvas `revision` that was rendered.
- `ink_stroke` accepts `bounds: "clamp"` to pull finite out-of-canvas
  coordinates onto the canvas edge (counted in the result as `clamped`).
  The default `"reject"` keeps the original whole-stroke rejection.
  NaN/infinite/extreme values are rejected in both modes. Results carry
  `committed`, `changed`, `outcome` (`committed`/`noop`/`unknown`),
  `clamped` and `revision`.
- `ink_status` (and the `ink_new` result) report `revision`, a
  `protocol` block (compatibility version + capability list, so clients
  feature-detect instead of guessing) and `metrics` (command/stroke
  counts, clamped points, previews, uptime, peak RSS).
- QA: `qa/test_mcp.py`, `qa/test_batch.py`, `qa/test_batch_fault.py`
  (engine-death fault injection), `qa/bench.py` (single vs batch round
  trips, wall time, PNG identity, peak RSS).

Brushes exposed: pen / soft / eraser / marker (4 of the official 58).
Saved `.ink` documents keep their layers; the CLI does not reopen `.ink`
files — replay the command log (`sample/*.jsonl`) to reproduce a drawing.

## Build and run

Requires Rust stable; first build fetches crates from the network.

```sh
cargo build --locked --manifest-path tools/ink-pen/Cargo.toml -j 1
mkdir drawing-1
./tools/ink-pen/target/debug/ink-pen ./drawing-1 < tools/ink-pen/sample/smoke.jsonl
./tools/ink-pen/target/debug/ink-pen ./drawing-2 < tools/ink-pen/sample/night-train.jsonl
```

The output directory must be new/empty; existing files are never overwritten.
MCP: point a local stdio MCP client at
`python3 tools/ink-pen/inkpen_mcp.py /abs/path/to/ink-pen /abs/path/to/new-private-dir`.

## Examples

| Cup cat (64 strokes) | Night train in snowy mountains (484 strokes) |
| :---: | :---: |
| ![Cup cat drawn stroke by stroke](tools/ink-pen/examples/Mug-Cat.png) | ![Night train in snowy mountains](tools/ink-pen/examples/03-night-train.png) |

- `tools/ink-pen/examples/Mug-Cat.png` / `.ink` — cup cat, 64 strokes
  (`sample/mug-cat.jsonl`).
- `tools/ink-pen/examples/03-night-train.png` / `night-train.ink` — night
  train in snowy mountains, 484 strokes / 717 commands, 5 drawing layers
  (`sample/night-train.jsonl`, score in `sample/rail.py`).
- QA notes and tests: `tools/ink-pen/qa/`.

## License

GPL-3.0, same as upstream InkStudio (see `LICENSE`); the InkPen Lab
addition is GPL-3.0-only. Upstream copyright notices are retained.
