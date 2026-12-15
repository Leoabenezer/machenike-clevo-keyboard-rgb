# Machenike / Clevo Keyboard RGB Animator

![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078D6?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%2B%20(Stdlib%20Only)-3776AB?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-green?style=flat-square)

Stuck on a single keyboard backlight color? Does Control Center fail to open, crash after a Windows update, or offer zero animation effects on your older **Machenike** or **Clevo** laptop?

This lightweight, zero-dependency Windows utility brings your keyboard lighting to life with **15 built-in effects**, custom color pickers, live speed and brightness sliders, a quiet background daemon, and optional Windows login autostart — without needing any third-party Python packages or running bloated OEM suites.

> **Hardware-Safe by Design:** Uses only the official **`SetDCHU_Data(103, ...)`** (`SetKBLED`) command and read-only **`GetDCHU_Data_Buffer(13, ...)`** (`KB Type` query) through `InsydeDCHU.dll`. It **never** probes or writes to touchpad, fan, thermal, power, or airplane-mode ACPI registers.

---

## Why Use This?

- **Fixes "stuck on green / static color" keyboards** on older Clevo-based gaming laptops whose firmware defaults to 1-zone software-controlled RGB.
- **Zero bloat:** Pure Python + built-in `tkinter` GUI (`~50 KB` single script). No Electron, no background telemetry, no extra pip installs.
- **15 smooth animations & modes:**
  - *Animated:* **Spectrum Flow** (`rainbow`), **Slow Rainbow** (`cycle`), **Rainbow Breathe** (`breathe`), **Color Breathe** (`breathe-color`), **Aurora Glow** (`aurora`), **Cyberpunk Neon** (`cyberpunk`), **Sunset Drift** (`sunset`), **Ocean Tide** (`ocean`), **Ember Fire** (`fire`), **Neon Pulse** (`pulse`), **Red / Blue Flash** (`police`)
  - *Multi-color / Static:* **3-Color Fade** (`sequence-fade`), **3-Color Step** (`sequence-step`), **Solid / Zones** (`static`), **Lights Off** (`off`)
- **Works hands-free after reboot:** Close the window to hand off seamlessly to the silent `--background` daemon, with automatic Windows login startup (`HKCU\...\Run`) and post-boot re-assertion so OEM hotkey helpers don't reset your color.
- **Automatic driver discovery:** Finds `InsydeDCHU.dll` across standard Control Center folders, `DriverStore\FileRepository\acpibridge*`, `WindowsApps\CLEVOCO.*`, `--dll`, or `CLEVO_DCHU_DLL`.

---

## Possible Compatible Models

Many laptops sold by Machenike and global gaming brands share **Clevo** barebone motherboards and use the same Insyde **`AcpiBridge`** (`ACPI\CLV0001` / `ACPI\CLV0002`) + **`InsydeDCHU.dll`** interface.

> **Test your laptop in 5 seconds:** Run `python keyboard_rgb.py --check`. If it detects `ACPI\CLV0001` / `CLV0002`, resolves `InsydeDCHU.dll`, and prints a `KB Type`, your laptop uses this protocol.

### Machenike Laptops

| Model Series | ODM / Chassis | Compatibility | Notes |
|---|---|---|---|
| **T58 Series** (`T58`, `T58-V`, `T58-VA`, `T58-VB`, `T58-D`, `T58-G`, `T58-X`) | **Clevo** (`NH50` / `NH55` — e.g., `NH50RA`, `NH50RC`, `NH55HP`, `NH55DP`) | **Compatible** | Works out of the box on DCHU RGB models (`KB Type 6` 1-Zone, or `--zones` on 3-Zone units). |
| **T58-Ti / T58-Tix / T57** *(older batches)* | **Clevo** (`N850` / `NH50` era) | **Conditional** | Supported if running Windows DCHU `InsydeDCHU.dll` with an RGB keyboard. Single-color (red/white-only) hardware can adjust brightness only. |
| **F117-7 / F117-7P** *(Clevo generations)* | **Clevo** (`NP50` / `NP70` — e.g., `NP50DE`, `NP50PNP`, `NP71PNP`) | **Conditional** | Works if your unit uses `InsydeDCHU.dll` `SetKBLED` (1-Zone/3-Zone). Variants using per-key ITE USB-HID controllers cannot address individual keys via `cmd=103`. |
| **M7** *(laptop, not mouse)* & Clevo-batch **T90** | **Clevo** (`NH57` / `NH58` / `N`-series batches) | **Conditional** | Works only on batches built on Clevo boards with `InsydeDCHU.dll`. |
| **T90 Plus, F117-B, F117-V, F117-FP, S15, S16, L16** | **Tongfang** (`GK5CN`, `GK7CN`, `GM5ME0W`, `PF`, `PH`, `GMX`) | **Not Compatible** | Uses Tongfang Control Center / ITE USB-HID instead of Clevo `InsydeDCHU.dll`. |

### Other Clevo Barebones & Global OEM Equivalents

If your Windows 10/11 laptop is built on one of these **Clevo DCHU chassis** with a 1-Zone or 3-Zone RGB keyboard and `AcpiBridge` installed, it is a strong candidate:

- **Clevo Chassis Families:** `NH50`, `NH55`, `NH58`, `NH70`, `NP50`, `NP70`, `N850`, `N870`, `N950`, `PB50`, `PB51`, `PC50`, `P650`, `P775`, `P955` *(DCHU generations)*
- **Gigabyte:** `G5` (`KC`, `GD`, `MD`), `G7` (`GD`, `MD`, `KE`), `A5`, `A7` *(Clevo NH/NP-series variants)*
- **Hasee:** `Z7`, `Z7-CT`, `Z8`, `K670`, `TX8`, `T5G`
- **Other Clevo Resellers:** **Sager**, **Schenker / XMG** *(Clevo-based Core / Focus / Apex)*, **TUXEDO** *(Clevo models on Windows)*, **Eluktronics**, **Dream Machines**, **PCSpecialist**, **Monster**, **Thunderobot / Shinelon** *(Clevo batches)*, and **NovaCustom** *(stock Insyde firmware)*

*(Note: Laptops from earlier pre-DCHU Control Center 1.0/2.0 generations that lack `InsydeDCHU.dll` are not directly supported unless `InsydeDCHU.dll` + `AcpiBridge` are present.)*

---

## Quick Start

1. **Make sure prerequisites are met:**
   - **Windows 10 / 11 (64-bit)**
   - **Python 3.10+** with **tcl/tk** enabled (check via `python --version`)
   - Your OEM **AcpiBridge** / **Clevo Control Center** driver (`InsydeDCHU.dll` is **not** bundled here — it stays on your PC from Windows Update or your OEM driver package)
2. **Download or clone this repository**, then check hardware detection:
   ```powershell
   python keyboard_rgb.py --check
   ```
3. **Launch the app:**
   Double-click **`Start Keyboard RGB.bat`** (or run `python keyboard_rgb.py`).
4. Pick an animation, dial in **Speed** and **Brightness**, and optionally check **Start automatically on Windows login**.

Want to pre-configure defaults? Copy `keyboard_rgb_config.example.json` to `keyboard_rgb_config.json` (ignored by `.gitignore` so personal configs never get committed).

---

## 1-Zone vs. 3-Zone Keyboards

Different Clevo motherboards wire their RGB LEDs differently:

- **1-Zone Full-Keyboard RGB (Default — e.g., `KB Type 6`):** The entire keyboard shares one backlight channel (`0xF0`/`0xF1`/`0xF2` all set the whole keyboard). Use **3-Color Fade** or **3-Color Step** to animate between multiple colors over time.
- **3-Zone Keyboards (e.g., `KB Type 2`):** Left (`0xF0`), Center (`0xF1`), and Right (`0xF2`) illuminate independently. Enable **3-Zone Keyboard (Left / Mid / Right)** in the GUI or pass `--zones` in the CLI to run wave animations or set 3 separate static colors.
- **Older 7-bit Clevo EC Variants:** If colors wrap or flicker past 50%, enable **7-bit Scale (0-127, older Clevo)** or pass `--half-range`.

---

## CLI Reference

```powershell
# Check platform, ACPI\CLV0001 bridge, InsydeDCHU.dll path, and KB Type
python keyboard_rgb.py --check

# List all 15 effects
python keyboard_rgb.py --list

# Run an animation headless in the terminal
python keyboard_rgb.py --cli --effect aurora --speed 1.2 --brightness 100

# Set a static solid color
python keyboard_rgb.py --effect static --color "#00D4FF" --brightness 80

# 3-zone hardware: independent Left / Mid / Right colors or rainbow wave
python keyboard_rgb.py --zones --effect static --left "#FF2A6D" --mid "#05D9E8" --right "#9D4EDD"
python keyboard_rgb.py --zones --effect rainbow --speed 1.0

# Background daemon & Windows login autostart
python keyboard_rgb.py --background
python keyboard_rgb.py --stop-background
python keyboard_rgb.py --install-autostart
python keyboard_rgb.py --uninstall-autostart
```

<details>
<summary>All CLI Flags</summary>

| Flag | Description |
|---|---|
| `--check` | Prints system/board model, `ACPI\CLV0001` bridge status, `InsydeDCHU.dll` path, and read-only `KB Type`. |
| `--cli` | Run headless in terminal without opening the GUI window. |
| `--dll <path>` | Explicitly specify `InsydeDCHU.dll` (file or containing directory). |
| `--zones` | Drive Left (`0xF0`), Mid (`0xF1`), and Right (`0xF2`) independently for 3-zone Clevo models. |
| `--half-range` | Scale RGB channels to `0–127` instead of `0–255` for 7-bit Clevo EC variants. |
| `--effect <name>` | Select any effect from `--list`. |
| `--speed <float>` | Speed multiplier (`0.2`–`3.0`, default `1.0`). |
| `--brightness <0-100>` | Backlight brightness percentage (default `100`). |
| `--color <#RRGGBB>` | Base color used by `static`, `breathe-color`, and `pulse`. |
| `--left`, `--mid`, `--right` | Custom colors (`#RRGGBB`) for 3-zone mode and 3-color sequence effects. |
| `--fps <1-60>` | Animation frame rate (default `25`). |
| `--duration <sec>` | Run CLI mode for `N` seconds and exit. |
| `--restore-default` | Restore `#00FF23` at `100%` brightness on CLI exit. |

</details>

---

## Troubleshooting

- **`InsydeDCHU.dll` was not found:** Make sure your OEM **Control Center / AcpiBridge** driver is installed, pass `--dll "C:\path\to\InsydeDCHU.dll"`, set `CLEVO_DCHU_DLL`, or drop `InsydeDCHU.dll` beside `keyboard_rgb.py`.
- **Keyboard stays stuck or ignores changes on Windows 11:** Open **Windows Settings → Personalization → Dynamic Lighting** and turn **off** *Use Dynamic Lighting on my devices* so Windows doesn't override EC LED writes.
- **Backlight freezes completely (even on boot):** Shut down, unplug AC power, and hold the power button for 30–40 seconds to drain and reset the Embedded Controller (EC).
- **Whole keyboard shows one color even with `--zones` enabled:** Your hardware is **1-Zone** (like `KB Type 6`). Uncheck *3-Zone Keyboard* and use *3-Color Fade* or *3-Color Step* instead.

---

## Protocol Notes (`InsydeDCHU.dll` / `SetKBLED`)

Calls `SetDCHU_Data(103, buffer, 4)` with 4-byte little-endian frames:

- `0xE0`: `[0x01, 0xB0, 0x07, 0xE0]` (`0xE007B001`) — enable software RGB mode
- `0xF4`: `[brightness_0_to_191, 0x00, 0x00, 0xF4]` — set brightness (`0`–`191` / `0xBF`)
- `0xF0` / `0xF1` / `0xF2`: `[G, R, B, subcmd]` — write Left / Center / Right color bytes *(including a cyan EC glitch guard when `R=0, G>=254, B>127`)*

---

## License

MIT License — see [LICENSE](LICENSE).
