from .vrchatgroupsync import VRChatGroupSync


async def setup(bot):
    await bot.add_cog(VRChatGroupSync(bot))
