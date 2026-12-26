from .griffonmodlog import GriffonModLog

__red_end_user_data_statement__ = (
    "This cog stores, per server, the time a member joined and the invite link "
    "and invite name used to join. This data is removed when the member leaves "
    "the server, or when the member asks for it to be deleted. It also stores "
    "the named invites created with the invites commands."
)


async def setup(bot):
    await bot.add_cog(GriffonModLog(bot))
