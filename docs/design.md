# Design

A dark "listening room": graphite panels, cover art up front, one accent colour, and amber for
anything that needs a second look. Album-first navigation borrowed from streaming apps; status
lamps and a segmented level meter borrowed from hi-fi front panels. The desktop app
(`src/tonearm/desktop/theme.py`, `widgets.py`) is the reference implementation; the web version
uses the same tokens.

![Album page](screenshot-converting.png)

## Colour

| Token | Value | Used for |
|---|---|---|
| ground | `#0E1113` | window background, gaps between panels |
| panel | `#161A1D` | sidebar, main page, details panel |
| raised | `#1D2226` | cards, audio card, verdict card |
| raised-2 | `#252C31` | selected row, hovered card, chips |
| field | `#111517` | text boxes, segmented controls |
| sheet | `#191E21`, border `#2A3135` | modal sheets |
| line | `#262C30` | table rules, dividers |
| line-2 | `#3A4246` | outline buttons, switch off |
| text | `#E9EEED` | primary text |
| text-2 | `#A3AEAD` | secondary text |
| text-3 | `#8B9796` | labels, column headers |
| accent | `#5FD3BC` (teal, default); `#F0B45A` amber, `#A99BFF` violet, `#6CB4FF` blue | primary actions, "ok" lamps, meter |
| on-accent | `#08201B` | text and icons on accent |
| warn | `#F0B45A`, text `#F7C977`, fill `#3A2E1B` | worth a look, needs attention |
| busy | `#6CB4FF` | working lamp |
| error | `#F07A70` | failed, damaged |
| idle | `#5F6B6B` | waiting, not checked |
| job bar | `#0A0D0F`, top border `#1E2427` | bottom bar |
| meter off | `#1B2A2A` | unlit segments |
| focus | `#8FE6D6` | keyboard focus rings only |

The album header band takes a dark tint of the cover's dominant colour (value 0.24, saturation
0.22–0.5), so white titles always read.

## Type

| Role | Font | Size / weight |
|---|---|---|
| Album title | Bricolage Grotesque | 74 px / 800, shrinks to fit one line (min 34) |
| Page title | Bricolage Grotesque | 46 px / 800 |
| Sheet title | Bricolage Grotesque | 34 px / 800 |
| Card title, verdict | Bricolage Grotesque | 26–28 px / 700–800 |
| Body, buttons | Manrope | 14 px / 400–800 |
| Small, captions | Manrope | 12–13 px |

Sentence case everywhere; no all-caps labels; numbers use a real minus sign (−3.1 dB).

## Shape and spacing

- Panels: radius 12, 8 px gaps between them and around the window.
- Buttons: pills (fully rounded), 38–44 px high; primary = accent fill, secondary = 1 px outline,
  "light" = text-colour fill with dark text (the details panel's main action).
- The album's main action (Play) is a 56 px round accent button.
- Track rows: 46 px, radius 8, 2 px apart; selected = raised-2.
- Album cards: radius 10, cover radius 6, at least 150 px wide, as many columns as fit.
- Chips: 26 px high, outline (`#4A5872`) for facts, accent tint for good news, warn fill for problems.

## Components

- **Status lamp**: 8 px dot with a 3 px soft halo for ok, busy and warn; no halo for idle.
- **Meter**: 32 segments, 10 px high, 3 px gaps; lit segments glow in the accent colour. With no
  progress to report, a group of 6 lit segments sweeps across.
- **Quality badge** on album cards: outlined, 11 px / 800. Hi-Res in accent, lossless neutral,
  lossy in amber.
- **Promise line** in the Convert sheet: a lamp and one sentence saying what will happen to the
  audio ("All 8 tracks stay bit-perfect…"), amber when "Bit-perfect only" blocks the choice.
- **Edited fields**: label gets ", edited" and turns accent; the box border turns accent. Fields
  whose values differ show "Multiple values: a, b" as a placeholder.
- **Spectrogram**: time left to right, 0 Hz to half the sample rate bottom to top, a teal colour
  map (`#06090A` → `#1C4766` → `#46AAAF` → `#8FE6D6` → `#E8FFF8`), and a dashed amber line with
  a label at a suspicious cut-off.
- **Player bar**: an 84 px panel between the page and the job bar, shown while the queue has
  tracks. Left: 52 px cover (opens the album), title 14 px / 800 white, "artist · album" 12 px
  text-2, and an amber line when something went wrong. Middle: shuffle, previous, a 40 px round
  accent play/pause, next, repeat (accent when on; a "1" in the arrows for one track), then the
  elapsed time, the seek bar (4 px groove `#2A3236`, accent for what has played, a 12 px white knob
  on hover) and the length. Right: the output button, volume, the queue button.
- **Output button**: a lamp and a few words for what reaches the device: accent "Bit-perfect" or
  "No resampling" in bit-perfect mode, idle "Shared output", amber "Resampled to 48 kHz" (web:
  idle "Browser"). Its menu explains it in sentences and holds the bit-perfect switch and the list
  of outputs. In bit-perfect mode the volume slider is off: the DAC or amplifier sets the volume.
- **Playing track**: in track lists and the queue, the number becomes the accent bars icon (pause
  icon while paused) and the title turns accent; hovering a number shows a play button.
- **Queue panel**: 312 px, in the place of the details panel; 50 px rows with number, title,
  "artist · album" and length; tracks already played in text-3; drag to reorder.
- **Album actions**: Play is the 56 px round accent button; Convert sits next to it as a 56 px
  round outline button.
- Focus rings show for keyboard focus only, never after a mouse click.

## Screens

| | |
|---|---|
| ![Albums](screenshot-albums.png) | ![Convert](screenshot-convert.png) |
| ![Edit album details](screenshot-details.png) | ![Quality check](screenshot-quality.png) |
