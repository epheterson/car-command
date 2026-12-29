# Lucid

Car Command reads a Lucid through [CarConnectivity-connector-lucid](https://github.com/epheterson/CarConnectivity-connector-lucid), which talks to the same mobile API the Lucid app uses. It is unofficial: not made or endorsed by Lucid, and Lucid can change that API. The connector is pinned at 0.5.1 in the images.

## Models

The Gravity, tested here daily on a 2026 car. A Gravity gets no release notes for a waiting software update.

The Air uses the same connector and is untested. If you have one, [say how it goes](https://github.com/epheterson/car-command/issues).

## Connect

**Settings › Cars and sources › Add a source › Lucid**: your Lucid e-mail and password, once. No file and no restart. Without the site, `make lucid-login` asks in a terminal and writes `stack/secrets/lucid-token.json` (mode 600).

History starts the day you connect: there is no Lucid history to import, so connect early.

## What is stored

| What | Where | How |
|---|---|---|
| Your password | nowhere lasting | Sealed with `CC_SECRET_KEY` for the connector to pick up, used for one login, then deleted. If the connector has not picked it up within two minutes it is deleted anyway. |
| The refresh token Lucid returns | the `cc_sources` table in your database; a copy in the connector container's run directory (mode 600) | Sealed with `CC_SECRET_KEY` and bound to its own row, so a copy moved to another row opens as nothing. It is the only Lucid credential kept. |
| Drives, charges, positions, readings | your database, in your volume | Nothing is sent anywhere by this source. |

The connector logs in with the refresh token only. Lucid's sign-in goes from the connector container to Lucid and nowhere else.

## How often it asks Lucid

- **Parked: every 60 seconds** (`CC_POLL_IDLE_S`). **Driving: every 15 seconds** (`CC_POLL_DRIVING_S`), which is the connector's floor; a smaller value stops the connector.
- One request reads every car on the account. Lucid's session token lasts five minutes, so about 15 refreshes an hour on top.
- Lucid rate-limits per account. When it refuses, the connector waits 5 seconds, then doubles up to 15 minutes, and returns to normal after one good poll. **Run one logger per account**: not Car Command beside another tool polling the same login. The Lucid app alongside is fine.

## Does it wake the car

A poll never asks the car to wake: the connector sends a wake only as a command, and never sets the library's automatic wake. Commands are off in Car Command until you turn them on in Settings › Commands ([commands](commands.md)); a command sent to a sleeping Lucid wakes it first, then sends. The charging hold, if you turn it on, sends commands.

**Measured:** over 30 days of 60-second polls, the Gravity reported offline (Lucid's sleep) for 615 of its 700 recorded hours. Polling does not keep the car awake. The 12V itself is not measured.

## Revoke

- **In Car Command:** Settings › Cars and sources, remove the Lucid source. Its row, with the sealed token, is deleted from the database. With a token file, empty `stack/secrets/lucid-token.json` and restart the connector (`docker compose -f stack/docker-compose.yml up -d --no-deps cc`).
- **At Lucid:** removing the source forgets the token here but does not cancel it. Changing your Lucid password does.
- **Backups:** a dump holds the sealed token, and the key is not in it ([backups](install.md#backups)).

## Troubleshooting

[Lucid stops answering](troubleshooting.md#lucid-stops-answering), and the token file that Docker made a directory.
