# 📜 Epic Seven Secret Shop Macro

A macro for **Epic Seven** on **Google Play Games for PC**. It keeps refreshing the Secret Shop and buys **Mystic Medals** and **Covenant Bookmarks**. Buying **Friendship Points** is optional.

It runs **in the background**: clicks are posted straight to the game window, so your mouse and keyboard stay free while it runs.

---

## ✨ Features

* **Background operation:** your real cursor never moves, and the game window can sit behind other windows.
* **Any window size:** resize the game window freely; the scale is calibrated automatically.
* **What it buys**
  * Always: Mystic Medal, Covenant Bookmark
  * Optional: Friendship Points (checkbox in the GUI, can be toggled while running)
* **Fast refreshes:** instead of a fixed delay, it detects the moment the new list has finished sliding in. If the game is slow to load, it simply waits longer.
* **Light on CPU:** buttons are searched only around their last known position, item icons only in the icon column at half resolution, and the process runs at *below normal* priority.
* **GUI:** set the number of refreshes, see a purchase counter per item, pause/resume with F9. When it finishes, a result dialog pops up and the taskbar icon flashes.

## ⚙️ How it works

```
click [Refresh] → click [Confirm] → wait until the new list stops moving
  → find targets in the upper half of the list and buy them (re-checks the screen after every purchase)
  → scroll the list down with the mouse wheel → wait until it stops
  → find targets in the lower half and buy them
```

| Part | How |
| :--- | :--- |
| Screen capture | `PrintWindow(PW_RENDERFULLCONTENT)` on the game view window (`CROSVM_1`) only |
| Clicks / scrolling | `WM_LBUTTONDOWN/UP` and `WM_MOUSEWHEEL` sent to the game view window with `PostMessage` |
| Image matching | OpenCV `matchTemplate` (`TM_CCOEFF_NORMED`) |
| Window size | captures are scaled to the reference size (1808×1017) before matching; only click coordinates are mapped back to the real window |
| Refresh finished? | continues once the list area ① differs from the previous list and ② stays the same over consecutive frames |

## 📦 Requirements

* Windows 10/11
* Epic Seven running in Google Play Games for PC
* Python 3.10+ (tested on 3.11)

```bash
pip install -r requirements.txt
```

## ▶️ Usage

1. Start Epic Seven and open the **Secret Shop**.
2. Run the macro:
   ```bash
   python final_upgrade4.py
   ```
3. Enter the number of refreshes and press **Start**. Tick **Buy** under Friendship Points if you want those too.
4. Press **F9** to pause/resume. Close the window to stop completely.

> ⚠️ **Don't minimize the game window.** Windows doesn't render minimized windows, so there is nothing to capture, and the game may pause in the background. Cover it with other windows or make it small instead.

## 🌐 Game language

The **button** templates (`refresh.png`, `confirm.png`, `target0_cancel.png`, `test.png`) were captured from the **Korean** client, so they contain Korean text. Item icons (`t0`–`t2`) look the same in every language.

If your client is in another language, replace the four button images with your own captures:

1. Set the game window so the game view is **1808×1017**, or set `REF_CLIENT_SIZE` to the size you capture at.
2. Crop each button tightly (same framing as the originals) and save it under the same file name.

The game window is found by its title. `GAME_WINDOW_PREFIXES` already covers `에픽세븐`, `Epic Seven`, `Epic 7` and `EPIC SEVEN`. If your window title is different, add it there.

## 🔧 Settings

All settings are at the top of `final_upgrade4.py`.

| Setting | Default | Description |
| :--- | :---: | :--- |
| `PAUSE_HOTKEY` | `F9` | pause / resume hotkey |
| `GAME_WINDOW_PREFIXES` | see above | the game window title must start with one of these |
| `REFRESH_MIN_WAIT` / `REFRESH_MAX_WAIT` | 1.2 / 6.0 s | min / max wait after a refresh |
| `WHEEL_NOTCHES` | 8 | wheel notches used to scroll the list down |
| `PAY_TIMEOUT` | 1.5 s | how long to wait for the purchase popup |
| `TOAST_WAIT` | 1.2 s | wait for the "item acquired" toast to fade (only after a purchase) |
| `ITEM_CONFIDENCE` | 0.85 | match threshold for item icons |
| `BUTTON_GRAYSCALE` | `True` | match buttons in grayscale (set `False` if buttons get misdetected) |

## 🖼️ Template images

| File | What it is |
| :--- | :--- |
| `t1.png` | Mystic Medal icon |
| `t2.png` | Covenant Bookmark icon |
| `t0.png` | Friendship Points icon |
| `refresh.png` | Refresh button |
| `confirm.png` | Confirm button of the refresh popup |
| `target0_cancel.png` | Cancel button of the purchase popup (Buy is to its right) |
| `test.png` | Buy button in the shop list (used to locate the list for scrolling) |

## ⚠️ Disclaimer

* Using macros may violate the game's terms of service and can get your account penalized. **Use at your own risk.**
* Game updates that change the UI may require re-capturing the template images.
