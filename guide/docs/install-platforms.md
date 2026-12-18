---
sidebar_position: 2
---

# Raspberry Pi, NAS and Portainer

Spooler's Docker image is built for both `amd64` (ordinary PCs and most NAS boxes) and `arm64` (a Raspberry Pi with a 64-bit system, and ARM NAS boxes). Everywhere, you use the same [compose file](getting-started.md#install-with-docker). This page covers what each platform does differently.

:::note[Help us check these steps]
These steps follow each platform's own documentation, but not every one has been tried with Spooler. If something is different on yours, tell us in [issue #15](https://github.com/spooler-v2/spooler-v2/issues/15). Leave out IP addresses and passwords.
:::

## What every install needs

- **Host networking.** The compose file runs both containers with `network_mode: host`. Spooler finds printers with a UDP broadcast and talks to them directly, which doesn't work through Docker's own network. Keep this line on every platform. It's also why Spooler needs a Linux host: on macOS and Windows, [install with Python](getting-started.md#install-with-python) instead.
- **Free ports.** Because of host networking, the containers use the host's own ports:

  | Port | Used by |
  |---|---|
  | 8080 | Spooler's pages and WebSocket (HTTP) |
  | 8443 | Spooler's pages and WebSocket (HTTPS) |
  | 8765, 8766 | the old WebSocket ports, for older clients (removed in 3.1) |
  | 7912 | Spoolman |

  If another app already uses one of Spooler's ports, set another in a `.env` file next to `docker-compose.yml`, for example `HTTP_PORT=8090`. The other settings are `HTTPS_PORT`, `WS_PORT` and `WSS_PORT`. For Spoolman, change `SPOOLMAN_PORT` in the compose file, and enter the new address under **Settings → Services and data**.
- **A place for the data.** The compose file keeps the data in two Docker volumes, `spooler_data` and `spoolman_data`. They survive updates and restarts, and they work the same everywhere. A [backup](backup.md) is the easy way to move the data elsewhere.

## Raspberry Pi

Use a **64-bit** system, such as Raspberry Pi OS (64-bit). The image has no build for 32-bit ARM, so a 32-bit system can't run it. You can check with `uname -m`: it must say `aarch64`.

1. Install Docker with Docker's own script, then let your user run it:

   ```bash
   curl -fsSL https://get.docker.com | sh
   sudo usermod -aG docker $USER
   ```

   Log out and in again so the group change takes effect.
2. Then install as on any Linux machine:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/spooler-v2/spooler-v2/main/docker-compose.yml -o docker-compose.yml
   docker compose up -d
   ```
3. Open `http://<pi-address>:8080`.

Spooler writes to its data folder now and then, for example during a print. A USB SSD lasts longer than an SD card for this, but an SD card works.

## Synology

On a Synology NAS you use **Container Manager**, Synology's Docker app, in DSM 7.2 or later. It's in the Package Center on the models that support it.

1. In **File Station**, make a folder for Spooler, for example `docker/spooler`.
2. In **Container Manager**, open **Project** and press **Create**.
3. Give the project a name, choose the folder from step 1 as its path, and choose to create a `docker-compose.yml`. Paste in the [compose file](https://raw.githubusercontent.com/spooler-v2/spooler-v2/main/docker-compose.yml).
4. Finish the wizard. Container Manager downloads both images and starts the project.
5. Open `http://<nas-address>:8080`.

If you need a `.env` file (for another port, or `AUTH_ENABLED=false`), put it in the same folder in File Station, then stop the project and build it again.

## Unraid

Unraid has no compose support of its own. Install the **Docker Compose Manager** plugin from Community Applications. It lets you paste in a compose file.

1. Under **Docker**, scroll to **Compose**, press **Add new stack** and give it a name.
2. Open the stack's **Edit stack** → **Compose file**, paste in the [compose file](https://raw.githubusercontent.com/spooler-v2/spooler-v2/main/docker-compose.yml) and save.
3. Press **Compose up**.
4. Open `http://<unraid-address>:8080`.

Unraid users usually keep app data under `/mnt/user/appdata`. To keep Spooler's data there instead of in a Docker volume, change its volume line to:

```yaml
    volumes:
      - /mnt/user/appdata/spooler:/data
```

Spooler runs as root in its container, so the folder needs no special permissions. Change this before the first start. If Spooler already has data, make a [backup](backup.md) first and restore it after the change.

## Portainer

In Portainer, a compose file is a **stack**.

1. Open your environment, go to **Stacks** and press **Add stack**.
2. Give it a name, choose **Web editor** and paste in the [compose file](https://raw.githubusercontent.com/spooler-v2/spooler-v2/main/docker-compose.yml).
3. Press **Deploy the stack**.
4. Open `http://<server-address>:8080`.

Older versions of Portainer may refuse the `env_file` block, because its `required: false` line needs a newer Compose. If so, delete the three `env_file` lines, and put any setting under the `environment:` that's already there:

```yaml
    environment:
      DATA_DIR: /data
      HTTP_PORT: "8090"
```

## Updating

Wherever Spooler runs, an update means fetching the new image and recreating the containers. Spooler makes a backup by itself before it changes anything (see [Updating](backup.md#updating)).

- **Raspberry Pi, or over SSH on a NAS:** in the folder that holds `docker-compose.yml`, run `docker compose pull && docker compose up -d`.
- **Portainer:** open the stack, press **Update the stack**, and switch on re-pulling the image.
- **Unraid:** in the stack's menu, press **Update stack**, then **Compose up**.
