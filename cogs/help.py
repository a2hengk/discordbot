"""/help – listet alle Befehle, die DU benutzen darfst, nach Bereich sortiert.

Wird automatisch aus den registrierten Slash-Commands gebaut → neue Befehle tauchen von selbst auf.
"""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from core.bot import LunasBot

# Cog-Klassenname → Überschrift. Unbekannte Cogs landen unter "Sonstiges".
CATEGORIES = {
    "Moderation": "🔨 Moderation",
    "UserInfo": "🔎 Infos",
    "Automod": "🛡️ Automod",
    "AntiRaid": "🚨 Anti-Raid & Lockdown",
    "AntiNuke": "☢️ Anti-Nuke",
    "ReactionRoles": "🎭 Reaktionsrollen",
    "Roles": "🎭 Rollen-Panels (Buttons)",
    "Verification": "✅ Verifizierung",
    "Tickets": "🎫 Tickets",
    "Config": "⚙️ Einstellungen",
    "Utility": "🧹 Utility",
    "Help": "❓ Hilfe",
}
GAMES = {"RPS", "Speed", "Zahlenraten"}
FIELD_LIMIT = 1024


def can_use(command: app_commands.Command | app_commands.Group, perms: discord.Permissions) -> bool:
    """Darf jemand mit diesen Rechten den Befehl sehen? (Default-Rechte des Befehls bzw. seiner Gruppe)"""
    node = command
    while node is not None:
        required = node.default_permissions
        if required is not None and not perms.administrator and not perms >= required:
            return False
        node = node.parent
    return True


def flatten(command: app_commands.Command | app_commands.Group) -> list[app_commands.Command]:
    if isinstance(command, app_commands.Group):
        return [leaf for sub in command.commands for leaf in flatten(sub)]
    return [command]


def category_of(command: app_commands.Command) -> str:
    binding = command.binding
    name = type(binding).__name__ if binding is not None else ""
    if name in GAMES:
        return "🎮 Spiele"
    return CATEGORIES.get(name, "📦 Sonstiges")


def chunk_lines(lines: list[str], limit: int = FIELD_LIMIT) -> list[str]:
    """Zeilen so auf Blöcke verteilen, dass keiner über das Embed-Feld-Limit geht."""
    chunks, current = [], ""
    for line in lines:
        if current and len(current) + 1 + len(line) > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks


def build_help(tree: app_commands.CommandTree, perms: discord.Permissions, in_guild: bool = True) -> discord.Embed:
    sections: dict[str, list[str]] = {}
    for top in tree.get_commands(type=discord.AppCommandType.chat_input):
        for cmd in flatten(top):
            if not in_guild and cmd.guild_only:
                continue
            if not can_use(cmd, perms):
                continue
            sections.setdefault(category_of(cmd), []).append(f"`/{cmd.qualified_name}` – {cmd.description}")

    order = list(dict.fromkeys([*CATEGORIES.values(), "🎮 Spiele", "📦 Sonstiges"]))
    embed = discord.Embed(title="❓ Befehle", color=discord.Color.blurple(),
                          description="Rechtsklick auf einen User → **Apps → Userinfo** geht auch.")
    for category in order:
        for i, block in enumerate(chunk_lines(sorted(sections.get(category, [])))):
            if len(embed.fields) >= 25:
                break
            embed.add_field(name=category if i == 0 else f"{category} (weiter)", value=block, inline=False)
    embed.set_footer(text="Du siehst nur Befehle, für die du die Rechte hast.")
    return embed


class Help(commands.Cog):
    def __init__(self, bot: LunasBot):
        self.bot = bot

    @app_commands.command(name="help", description="Zeigt alle Befehle, die du benutzen darfst.")
    async def help(self, interaction: discord.Interaction):
        embed = build_help(self.bot.tree, interaction.permissions, in_guild=interaction.guild is not None)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: LunasBot) -> None:
    await bot.add_cog(Help(bot))
