---
sidebar_position: 5
---

# Camera

The printer's camera on its card, a picture of every finished print, a camera for Home Assistant, and two optional uses: spaghetti detection and picture collection.

## The live camera

Each printer card shows the printer's camera as a live picture. Spooler fetches it from the printer and passes it on behind your login, so the camera itself never has to be reachable from outside.

Spooler keeps **one connection per camera**, however many people are watching. Pictures for notifications and spaghetti detection come from that same connection. This matters for the CC2: its camera serves at most four streams at once, and opening and closing many can stop it until the printer is power cycled. When nobody has watched for a while, Spooler closes the connection. If the camera stops answering, Spooler tries again once a minute instead of hammering it.

Switch cameras off for everyone under **Settings → Features → Camera**.

## Print pictures

When a print ends, completes, is cancelled or fails, Spooler saves a picture from the camera with the print. You see it on the finished queue job, and on the print in [Statistics and history](history.md). A picture is about 50–150 KB, and it's removed together with its history entry.

Switch print pictures off under **Settings → Features → Print pictures**.

With **Automatic light** on (see [Printers](printers.md#automatic-light)), the light stays on until the end picture has been taken.

## A camera for Home Assistant

Home Assistant, or another program that can show an MJPEG camera, can read a printer's camera with an API key:

1. Under **Settings → API access**, switch on **Allow API access**, and create a key with the scope **Read only**, for the printer you want.
2. Spooler shows the camera's address to copy: `http://<spooler>:8080/api/camera/<printer id>`.
3. In Home Assistant, add the **MJPEG IP Camera** integration with that address and **Basic** authentication. Use any user name (`spooler` will do), and the key as the password.

`/api/snapshot/<print id>` gives a finished print's picture the same way. The key works only for these two addresses, not for anything else in Spooler. The [API page](api.md#authentication) has the details.

## Spaghetti detection *(off)* {#spaghetti-detection}

Spooler can watch a running print through the camera and tell you, with the picture, when it looks like it's failing (spaghetti). The detection is done by the open-source [Obico](https://github.com/TheSpaghettiDetective/obico-server) ML API, which you run yourself as a separate container. Spooler only sends it pictures and reads the answer. It never does anything to the printer.

### 1. Run the Obico ML API

Obico's ML API is built from the Obico source (about 1 GB to download). Run it on the machine that runs Spooler, or any machine Spooler can reach:

```bash
git clone https://github.com/TheSpaghettiDetective/obico-server.git
cd obico-server
cat > docker-compose.ml.yml <<'YAML'
services:
  ml_api:
    ports:
      - "3333:3333"
YAML
docker compose -f docker-compose.yml -f docker-compose.ml.yml up -d ml_api
```

This starts only the `ml_api` service, not the whole Obico server. To require an access token, set `ML_API_TOKEN` under `ml_api` → `environment` in the compose file first.

### 2. Set it up in Spooler

1. Under **Settings → Features**, switch on **Spaghetti detection**.
2. Under **Settings → Services and data → Spaghetti detection (Obico)**, fill in:
   - **Detector address**, for example `http://192.0.2.10:3333`.
   - **Detector access token**, only if you set `ML_API_TOKEN`.
   - **Spooler's address as the detector sees it**, for example `http://192.0.2.10:8080`. The detector fetches each picture from Spooler itself, so this must be an address its container can reach. Don't use `localhost` unless both run in the same network namespace.
3. Press **Test connection**.
4. Under **Settings → Notifications**, switch on **Possible print failure**, and **Include photo** if you want the picture.

### How it decides

While a printer prints, Spooler takes a picture every **Seconds between pictures** (60 by default). A picture counts as suspect when the detector's confidence is at least **Sensitivity** (50 % by default). When **Pictures in a row** are suspect (3 by default), you get one notification for that print. Lower sensitivity or fewer pictures in a row warns earlier, but gives more false alarms.

Each picture is handed to the detector on a one-time address that works once, for 30 seconds, and is never stored.

## Picture collection *(off)* {#picture-collection}

For building your own failure-detection data, Spooler can save a camera picture every 30 seconds while a print runs (adjustable from 10 to 600).

1. Under **Settings → Features**, switch on **Picture collection**.
2. Under **Settings → Services and data → Picture collection**, choose a folder. Nothing is saved until you do.

In Docker, mount that folder from the host, or the pictures are lost when the container is rebuilt. For example, add `- /home/you/print-dataset:/dataset` under `volumes` in `docker-compose.yml`, and enter `/dataset`.

Each print gets its own folder, with:

- its pictures;
- `pictures.jsonl`: progress and layer for each picture;
- `job.json`: the file name, start, end and how the print ended.

While a print runs, the card has two buttons, **Looks OK** and **Failing now**. Each takes a picture on the spot and keeps it with that label. Nothing is sent anywhere; whether to share pictures is up to you.
