---
sidebar_position: 5
---

# Camera

The live camera, print pictures, Home Assistant and spaghetti detection.

:::note[Being written]
This page is an outline. Each point below becomes a section with how it works and where to find it.
:::

- **Card camera:** the live feed on each card. One shared connection per printer, because the CC2 allows few streams.
- **Print pictures:** a picture when a print ends, kept with the print in the history.
- **Home Assistant camera:** an MJPEG address with a camera API key.
- **Spaghetti detection (off):** your own Obico detector watches running prints and notifies you with a picture. Settings → Integrations.
- **Picture collection (off):** a picture every 30 s during prints into a folder you choose, for building failure-detection data. Nothing is sent.
