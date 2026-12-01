# ARAM: Mayhem assistant

An on-demand ARAM: Mayhem companion for DeepSeek Harness: screen-top overlay, champion/augment/build data, live LCU state, local OCR, and nine `aram_*` tools.

## Important: game window mode

**League of Legends must run in Borderless or Windowed mode for the always-on-top icon and OCR to work.**

- Exclusive Fullscreen (`WindowMode=0` in `game.cfg`) covers normal Windows topmost windows;
- In game: **Esc → Video → Window Mode → Borderless**; no restart is required;
- This is a Windows limitation, not an identification or permission failure.

## Service and icon

- The local service does **not** auto-start with the plugin;
- Open the sidebar page and click **Service On**; click **Service Off** to stop the Python process;
- Turn on the desktop icon separately with **Desktop Icon On**; stopping the service also closes the icon.

![A champion summary beside three augment cards with recommendation scores](preview.svg)
