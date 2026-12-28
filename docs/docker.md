# Run in Docker

You need [Docker](https://docs.docker.com/get-started/get-docker/) with Compose.

## 1. Make a folder

```sh
mkdir -p ~/reposter-docker/data
cd ~/reposter-docker
curl -O https://raw.githubusercontent.com/Danipulok/telegram-reposter/main/compose.yaml
```

This makes a folder of its own with a `data` folder in it, and downloads `compose.yaml` there.

## 2. Add your config

Put it in `data/config.yaml`, set up as [Set up](setup.md) says. The session file and `<session>.deliveries.sqlite` are kept beside it. To keep the deliveries on a server instead, see [PostgreSQL](postgres.md): the image already has the driver.

## 3. Write `.env`

`.env` sits beside `compose.yaml`. Keep it private.

| Variable | What it sets |
| --- | --- |
| `REPOSTER_USER` | On Linux: your account's ids, so the reposter can write into `data` |
| `TELEGRAM_API_ID` | The `api_id` of your app |
| `TELEGRAM_API_HASH` | The `api_hash` of your app |
| `REPOSTER_REF` | Optional: a release or a branch to run instead of `main`, see [Run a release or a branch](#run-a-release-or-a-branch) |

1. On Linux, write your account's ids first:

    ```sh
    echo "REPOSTER_USER=$(id -u):$(id -g)" >> .env
    ```

2. Add the `api_id` and `api_hash` of your app:

    ```text title=".env"
    TELEGRAM_API_ID=your api_id
    TELEGRAM_API_HASH=your api_hash
    ```

??? failure "`sqlite3.OperationalError: unable to open database file` at the first start"
    On Linux, an account whose id is not 1000 sees this without `REPOSTER_USER`. Add it as [Write `.env`](#3-write-env) shows.

## 4. Log in once

```sh
docker compose run --rm reposter
```

It builds the image from `main`, or from the code `REPOSTER_REF` names, then asks for the login as [Run](run.md) says. Once it logs `Reposting.catch_up.end`, stop it with `Ctrl+C`.

## 5. Start it in the background

```sh
docker compose up -d
```

It starts again after a crash or a reboot.

## Read the log

```sh
docker compose logs -f
```

## Stop it

```sh
docker compose stop
```

It gets 90 seconds to send the posts it already received.

## Run another command

```sh
docker compose run --rm reposter check config.yaml
```

The other commands run the same way. Paths are from inside `data`.

## Run a release or a branch

1. Add `REPOSTER_REF=<its name>` to `.env`.
2. Build the image again and restart it:

    ```sh
    docker compose up -d --build
    ```

## Update

```sh
docker compose up -d --build
```

It builds the image again from the newest code on `main`, or from the code `REPOSTER_REF` names, and restarts it.
