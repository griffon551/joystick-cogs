# JoystickRoles: Joystick.tv subscriber roles for Red-DiscordBot

Gives Discord roles to Joystick.tv subscribers, **per subscription tier**, and takes them away when the subscription ends.

## How it works

1. A server admin authorises your Joystick bot app for their channel (OAuth, one time).
2. The cog keeps a WebSocket open to Joystick's gateway and listens for `subscribed` events and chat messages.
3. A member runs `[p]joystick link`, gets a one-time code by DM, and types `!link CODE` in the streamer's Joystick chat. That proves they own the Joystick account.
4. Linked members get the role mapped to their tier.
5. Every 30 minutes (and every time the gateway reconnects) the cog compares against Joystick's real subscriber list and removes roles from anyone who is no longer subscribed.

## Install the cog

```
[p]load downloader
[p]repo add joystick-cogs https://github.com/griffon551/joystick-cogs main
[p]cog install joystick-cogs joystickroles
[p]load joystickroles
```

Red installs the `aiohttp` requirement itself.

## Setup

**1. Create the Joystick bot** at joystick.tv (developer section), as a **confidential** client.
Register this redirect URI exactly: `https://localhost/callback` (any exact URL works if you pass it in step 3). Until you list the bot in the marketplace it can only be installed by you and up to 25 beta-tester streamers.

Copy the **Client ID** and **Client Secret**.

**2. Bot owner, once** (the message is deleted because it holds the secret; use a DM or a private channel):

```
[p]joystickset app <client_id> <client_secret> [redirect_uri]
```

**3. Discord server permissions**

- Give the bot the **Manage Roles** permission.
- Server Settings > Roles: drag the bot's role **above** every role it will hand out.

**4. Server admin, as the streamer**

```
[p]joystick connect
```

Open the link, approve, then copy the **whole address** from the browser's address bar (the page will show an error; that's expected) and run:

```
[p]joystick authcode <that address>
```

**5. Map tiers to roles**

```
[p]joystick tier set "Gold" @Gold Sub
[p]joystick tier set "Silver" @Silver Sub
[p]joystick tier default @Subscriber      (optional: anyone whose tier is unknown or unmapped)
[p]joystick tier list
```

**6. Members**: `[p]joystick link`, then `!link CODE` in Joystick chat.
`[p]joystick unlink` and `[p]joystick whoami` are there too.

**7. Check it works**

```
[p]joystick status
[p]joystick sync
```

First live test: link your own account while subscribed, check the role appears, then check it goes after the sub ends (run `[p]joystick sync` after it lapses).

## Commands

| Command | Who | What |
|---|---|---|
| `joystickset app <id> <secret> [redirect]` | bot owner | Store the Joystick app credentials |
| `joystick connect` / `authcode` / `disconnect` | admin | Authorise or revoke the Joystick channel |
| `joystick tier set/remove/default/list` | admin | Tier to role mapping |
| `joystick status` | admin | Gateway state, counts, last sync result |
| `joystick sync` | admin | Re-check everyone now (also forces past the empty-list guard) |
| `joystick debug` | admin | Show raw recent subscription payloads (see below) |
| `joystick logchannel [#channel]` | admin | Post subscriber count and role changes in a channel (omit to turn off) |
| `joystick replies on/off` | admin | Bot's "linked!" reply in Joystick chat |
| `joystick unlinkuser <member>` | admin | Remove someone's link and roles |
| `joystick link` / `unlink` / `whoami` | anyone | Manage your own link |

## Log channel

Optional. Run `[p]joystick logchannel #your-channel` (the bot needs Send Messages there). The cog then posts:

* Subscriber count changes, with the new or expired usernames (from events and from the 30-minute sync).
* Role changes for linked members: which roles were added or removed, and why (subscribe, tier change, expiry, or unlink).

Run `[p]joystick logchannel` with no channel to turn the notices off.

## Things to verify first (important)

* **The tier field name is a guess.** Joystick's public docs don't show tier fields yet.
The cog looks for `tier`, `tier_name`, `tier_id`, `level`, `plan` and similar, in `subscribed` events and in a chat message's `subscription` field. After your first real subscription, run `[p]joystick debug` to see the raw payload, then `[p]joystick tier list` shows every tier value it has seen but not yet mapped.
If the real field is named something else, add it to `_TIER_KEYS` in `util.py` (one line) or send me the payload. Until a tier is recognised, subscribers get the **default** role.
* **`GET /subscribers` returns usernames only**, no tier. So tiers are learned from events and from subscribers' chat lines.
The periodic sync keeps a known tier and only uses the list to decide who is still subscribed.
* **No documented "subscription ended" event**, so expiry is detected by the 30-minute sync. To change the interval edit `RECONCILE_EVERY_SECONDS`.
* **Safety guards:** a sync that fails partway never removes roles; an empty subscriber list is ignored (unless you run `joystick sync`) when several subscribers were known; subscribers the cog can't place are left alone rather than stripped.

## Security notes

* Tokens and the client secret are stored in Red's config on disk, in plain text like any other Red secret. Protect that data folder.
* The link code is shown in public chat, so someone could type it first and bind *your* Discord account to *their* Joystick name.
You are DMed on every successful link and can `unlink`; a Joystick account can only be linked to one Discord user at a time.
* Joystick refresh tokens rotate and replaying an old one revokes everything. The cog serialises refreshes and writes the new token to disk before using it.

## Troubleshooting

- Roles don't change: check the bot has Manage Roles and its role is above the managed roles. `[p]joystick tier set` warns if it can't assign a role.
- Status says "Authorisation lost": run `[p]joystick connect` again.
- Not sure what tier data Joystick sends: `[p]joystick debug`.

## Tests

From the repo root:

```
cd tests && python -m unittest test_util test_cog test_api_gateway
```

73 tests: pure logic, the cog's event/link/role/sync behaviour (with fake Discord objects), and the OAuth client and gateway against an in-process mock of Joystick (token rotation, concurrent 401s, 4401 handling, reconnects, stale sockets, pagination failures).

## What has *not* been tested

It has not been run inside a real Red instance or against the real Joystick/Discord services. The commands and Red integration (Config, decorators, `cog_load`) are checked by reading, linting, and fake objects only. Expect to fix small things on first run.
Commands are prefix commands only; hybrid/slash versions would be a small follow-up.
