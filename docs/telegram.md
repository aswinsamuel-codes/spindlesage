# Phone alerts through Telegram

SpindleSage can send short messages to a private Telegram group: leak alerts, cameras that stop watching, and recommendations that need an urgent approval. Phone alerts are **off** until you set them up.

> **Not a safety alarm.** Messages can arrive late or not at all. Keep your certified gas and leak detectors, alarms and site procedures. SpindleSage only tells people to go and look; it never controls machines.

**Not yet tried with a real Telegram message.** The sender has been tested only against a fake server. Use the test message below, and check that it arrives, before you rely on it.

## What you need

- A Telegram account on a phone.
- The SpindleSage server must be able to reach `api.telegram.org` over HTTPS.
- About 15 minutes.

## 1. Create the bot

1. In Telegram, open a chat with **@BotFather** (check the blue tick; it is Telegram's own bot).
2. Send `/newbot`.
3. Give the bot a name, for example `Bay 3 SpindleSage`, then a user name ending in `bot`.
4. BotFather replies with a **token**: two parts separated by a colon (`<digits>:<letters>`).

The token lets anyone send messages as your bot. Treat it like a password: never paste it in a chat, ticket, e-mail or screenshot, and never commit it.

## 2. Make a private group and add the bot

1. Create a new **group** in Telegram. Add the people who should get alerts.
2. Add the bot to the group (search for its user name).
3. Keep the group private: do not create a public link for it.

## 3. Find the group's chat ID

The chat ID is a number. Groups have negative numbers; larger groups ("supergroups") start with `-100`.

1. In the group, send `/start@` followed by your bot's user name, for example `/start@bay3_spindlesage_bot`. (A bot in a group only sees commands sent to it.)
2. On **your own computer**, open a browser and type this address, with your token in place of `<TOKEN>`:

   ```text
   https://api.telegram.org/bot<TOKEN>/getUpdates
   ```

3. Look for `"chat":{"id":-100...` with your group's title next to it. That number, with its minus sign, is the chat ID.

The token is part of that address. Type it only into your own browser. Do not share the address, a screenshot of it, or your browser history.

**If the page shows `"result":[]`:** send the `/start@...` message again and reload within a few minutes. Telegram keeps these updates only for a short time.

**If the group was upgraded to a supergroup later,** its ID changes. Repeat this step.

## 4. Put both values on the server

Both must be set, or neither. If only one is set, the API refuses to start and names the missing one.

**With Docker:** in `.env` (see [docker.md](docker.md)):

```text
SPINDLESAGE_TELEGRAM_BOT_TOKEN=<your bot token>
SPINDLESAGE_TELEGRAM_CHAT_ID=<your chat ID, for example -100...>
```

Then restart:

```bash
docker compose up -d
```

**Without Docker:** set both variables in the terminal that starts the API ([installation.md](installation.md#settings)), then restart the API.

## 5. Send a test message

1. Sign in to the dashboard as a **maintenance lead**.
2. On the machines page, the line about phone alerts should say "Phone alerts are on".
3. Click **Send test message**.
4. The dashboard says "Test message accepted for sending". That means SpindleSage has queued it, **not** that it arrived. Check the phone.

At most 3 test messages are allowed in 10 minutes. Each one is recorded in the audit trail.

**Success:** the group receives "SpindleSage test message, ... Nothing to do."

**If it does not arrive:** the dashboard shows "Phone alerts are failing" and a reason:

| Reason shown | What to do |
|---|---|
| Telegram refused the bot token | Copy the token again from BotFather. If you asked BotFather for a new token, the old one stops working |
| Telegram refused the chat | Check the chat ID (with its minus sign) and that the bot is still in the group |
| Telegram is limiting how fast messages may be sent | Wait; the server waits as Telegram asks and tries again |
| The server cannot reach Telegram | Check the server's internet access, firewall or proxy |
| Telegram has a fault / gave an unexpected answer | Wait and try again later |
| The sender has stopped working | Check the API log, then restart the API |

## What messages say

Messages pass through Telegram's servers, outside your site. So they carry only the machine ID, the severity and the time (UTC), for example:

```text
Possible leak, EMERGENCY, cnc-sim-01, 14:02 UTC. Experimental, go and check.
```

- Messages about simulated or recorded video start with `SIMULATED.`
- They never contain pictures, people's names, notes, addresses or the dashboard link.

| Event | Message |
|---|---|
| A new leak alert, or one that gets worse | "Possible leak, EMERGENCY ..." or "... WARNING ..." |
| A leak emergency still open | "Still open: possible leak ..." every 5 minutes in the first hour, then every 30 minutes, until someone acknowledges it **in SpindleSage** |
| A camera offline, blocked or without video for 60 seconds | "Camera view blocked, WARNING, ... Leaks are not being watched." Once per episode |
| A recommendation with an urgent ("immediate") approval | "Urgent approval waiting, ..." |

Limits:

- At most **20 non-emergency messages an hour**. The rest are held, and one summary later says how many were held. Emergencies are never held.
- After the API starts, camera messages wait 60 seconds so a restart does not report every camera.
- A message whose alert or approval was already handled is not sent.
- A non-emergency message that cannot be sent within 24 hours is dropped. Emergencies keep trying while the alert is open.
- A crash at the wrong moment can send a message twice.

## Send only

SpindleSage never reads Telegram messages. Nobody can acknowledge, approve or change anything from Telegram. To acknowledge a leak, sign in to the dashboard.

## Turn phone alerts off

Remove both variables, then restart the API.

If the token leaks, open @BotFather, choose your bot and revoke the token, then put the new one on the server.
