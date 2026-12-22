# Setup with GitHub (step by step)

Replace `YOURNAME` with your GitHub username and `[p]` with your bot's command prefix.

## 1. Put the repo on GitHub (once, on any computer with git)

1. On github.com, click **New repository**, name it `joystick-cogs`. Public is easiest.
   (A private repo also works, but then the bot's machine needs credentials to clone it.)
2. Unzip `joystick-redbot-cogs.zip`, open a terminal in the unzipped `joystick-redbot-cogs` folder and run:

```
git init
git add .
git commit -m "Add JoystickRoles cog"
git branch -M main
git remote add origin https://github.com/YOURNAME/joystick-cogs.git
git push -u origin main
```

3. Optional: edit `author` in `info.json` and `joystickroles/info.json` to your name first.

## 2. Create the Joystick bot (once)

1. At joystick.tv, open the developer / bot section and create a bot.
2. Choose **confidential** client type.
3. Set the redirect URI to exactly `https://localhost/callback`.
4. Copy the **Client ID** and **Client Secret**.
5. Until you list it in the marketplace, only you and up to 25 beta-testers can install it. Add the streamer as a beta tester if that isn't you.

## 3. Install the cog on your Red bot (in Discord)

```
[p]load downloader
[p]repo add joystick-cogs https://github.com/YOURNAME/joystick-cogs main
[p]cog install joystick-cogs joystickroles
[p]load joystickroles
```

Red installs the `aiohttp` requirement itself.

## 4. Give the bot your Joystick app credentials (bot owner, once)

Do this in a private channel or DM. The bot deletes the message because it holds the secret.

```
[p]joystickset app YOUR_CLIENT_ID YOUR_CLIENT_SECRET
```

## 5. Discord server permissions

- Give the bot the **Manage Roles** permission.
- Server Settings > Roles: drag the bot's role **above** every role it will hand out.

## 6. Connect the streamer's channel (server admin)

```
[p]joystick connect
```

1. Open the link while logged in to Joystick as the streamer, then approve.
2. The page you land on will likely show an error. That's expected. Copy the whole address from the browser's address bar.
3. Run: `[p]joystick authcode <the address you copied>`

## 7. Set roles

No tiers yet (one role for all subscribers):

```
[p]joystick tier default @Subscriber
```

When tiers exist:

```
[p]joystick tier set "Gold" @Gold
[p]joystick tier set "Silver" @Silver
[p]joystick tier list
```

## 8. Members link their account

1. `[p]joystick link` and the bot DMs a code.
2. Type `!link CODE` in the streamer's Joystick chat.
3. The role is applied straight away if they're subscribed.

## 9. Check it works

```
[p]joystick status
[p]joystick sync
```

First live test: link your own account while subscribed, check the role appears, then check it goes after the sub ends (run `[p]joystick sync` after it lapses).

## Updating later

On your computer, change files, then:

```
git add .
git commit -m "Describe the change"
git push
```

Then in Discord:

```
[p]cog update joystickroles
[p]reload joystickroles
```

Your links, tier mappings and tokens are kept across updates.

## Troubleshooting

- Roles don't change: check the bot has Manage Roles and its role is above the managed roles. `[p]joystick tier set` warns if it can't assign a role.
- Status says "Authorisation lost": run `[p]joystick connect` again.
- Not sure what tier data Joystick sends: `[p]joystick debug`.
