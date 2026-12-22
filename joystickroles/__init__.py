from redbot.core.bot import Red

from .joystickroles import JoystickRoles

__red_end_user_data_statement__ = (
    "This cog stores, per server, the Discord user ID of members who link their account together with "
    "their Joystick.tv username, plus the server's Joystick authorisation tokens. Members can remove "
    "their link at any time with the unlink command, and a data deletion request removes it as well."
)


async def setup(bot: Red) -> None:
    await bot.add_cog(JoystickRoles(bot))
