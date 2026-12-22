from pathlib import Path

path = Path("vrchatgroupsync/vrchatgroupsync.py")
text = path.read_text()

old = '''        await ctx.send(
            "Click the button to open a private form for the VRChat service account. "
            "The password is typed in the form and is not posted in chat.",
            view=SetAccountView(self),
        )'''

new = '''        prompt = (
            "Click the button to open a private form for the VRChat service account. "
            "The password is typed in the form and is not posted in chat."
        )
        if ctx.guild is not None:
            try:
                await ctx.author.send(prompt, view=SetAccountView(self))
            except (discord.Forbidden, discord.HTTPException):
                await ctx.send(
                    "I could not send you a DM. Check your privacy settings, or use this button here. "
                    + prompt,
                    view=SetAccountView(self),
                )
            else:
                await ctx.send(
                    "I sent you a DM with the button to set the VRChat service account."
                )
            return
        await ctx.send(prompt, view=SetAccountView(self))'''

if new not in text:
    if old not in text:
        raise SystemExit("Old setaccount block not found")
    text = text.replace(old, new, 1)
    path.write_text(text)
print("setaccount patch applied")
