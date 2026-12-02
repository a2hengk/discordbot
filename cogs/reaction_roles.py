"""Reaktionsrollen: Emoji unter eine Nachricht klicken → Rolle bekommen, Reaktion weg → Rolle weg.

Zwei Wege:
  /reaktionsrolle hinzufügen  → an eine BESTEHENDE Nachricht (eure eigene, per Link oder ID).
                                Der Bot setzt das Emoji als erste Reaktion drunter.
  /reaktionsrolle embed       → der Bot postet selbst ein Embed mit Liste "Emoji → Rolle"
                                und setzt alle Reaktionen. Spätere /hinzufügen aktualisieren die Liste.
  /reaktionsrolle entfernen   → Emoji wieder raus
  /reaktionsrolle liste       → alle Reaktionsrollen auf dem Server

Der Bot braucht im Kanal: Reaktionen hinzufügen + Nachrichtenverlauf lesen, und "Rollen verwalten".
Die Zuordnung liegt in der DB und im RAM-Cache – funktioniert also auch nach einem Neustart,
egal wie alt die Nachricht ist (die "raw"-Events kommen auch für nicht gecachte Nachrichten).
"""

from __future__ import annotations

import re

import discord
from discord import app_commands
from discord.ext import commands

from core.bot import LunasBot
from core.utils import role_problem

MAX_REACTIONS = 20  # Discord-Limit: 20 verschiedene Reaktionen pro Nachricht

MESSAGE_LINK_RE = re.compile(
    r"https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(?P<guild>\d+|@me)/(?P<channel>\d+)/(?P<message>\d+)"
)
ROLE_PAIR_RE = re.compile(r"(?P<emoji><a?:\w+:\d+>|[^\s<]+)\s*<@&(?P<role>\d+)>")


# ---------- reine Helfer (ohne Discord-Verbindung testbar) ---------- #


def emoji_key(emoji: discord.PartialEmoji | str) -> str:
    """Eindeutiger Schlüssel für ein Emoji.

    Server-Emojis → ihre ID (Name kann sich ändern). Unicode → das Zeichen ohne Variation
    Selector (U+FE0F), weil Discord "❤️" und "❤" je nach Client unterschiedlich schickt.
    """
    if isinstance(emoji, str):
        emoji = discord.PartialEmoji.from_str(emoji.strip())
    if emoji.id:
        return str(emoji.id)
    return (emoji.name or "").replace("️", "")


def parse_message_ref(text: str) -> tuple[int | None, int]:
    """Nachrichten-Link oder ID → (channel_id oder None, message_id). Ungültig → ValueError."""
    text = text.strip()
    if match := MESSAGE_LINK_RE.search(text):
        return int(match["channel"]), int(match["message"])
    if text.isdigit():
        return None, int(text)
    raise ValueError(text)


def parse_role_pairs(text: str) -> list[tuple[str, int]]:
    """'🎮 @Gamer 🎨 @Künstler' (als Rollen-Erwähnungen) → [('🎮', id), ('🎨', id)]."""
    return [(m["emoji"], int(m["role"])) for m in ROLE_PAIR_RE.finditer(text)]


# ---------- Cog ---------- #


class ReactionRoles(commands.Cog):
    group = app_commands.Group(
        name="reaktionsrolle", description="Rollen per Reaktion unter einer Nachricht vergeben",
        guild_only=True, default_permissions=discord.Permissions(manage_roles=True),
    )

    def __init__(self, bot: LunasBot):
        self.bot = bot
        # message_id → {emoji_key: role_id}
        self.mapping: dict[int, dict[str, int]] = {}

    async def cog_load(self) -> None:
        for row in await self.bot.db.fetchall("SELECT message_id, emoji, role_id FROM reaction_roles"):
            self.mapping.setdefault(row["message_id"], {})[row["emoji"]] = row["role_id"]

    # ---------- Reaktionen → Rollen ---------- #

    def _resolve(self, payload: discord.RawReactionActionEvent) -> tuple[discord.Guild, discord.Role] | None:
        if payload.guild_id is None or payload.user_id == self.bot.user.id:
            return None
        role_id = self.mapping.get(payload.message_id, {}).get(emoji_key(payload.emoji))
        guild = self.bot.get_guild(payload.guild_id)
        role = guild.get_role(role_id) if guild and role_id else None
        if role is None or role >= guild.me.top_role:
            return None
        return guild, role

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if (resolved := self._resolve(payload)) is None:
            return
        _, role = resolved
        member = payload.member
        if member is None or member.bot or role in member.roles:
            return
        try:
            await member.add_roles(role, reason="Reaktionsrolle")
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        if (resolved := self._resolve(payload)) is None:
            return
        guild, role = resolved
        member = guild.get_member(payload.user_id)
        if member is None or role not in member.roles:
            return
        try:
            await member.remove_roles(role, reason="Reaktionsrolle entfernt")
        except discord.HTTPException:
            pass

    # ---------- Aufräumen ---------- #

    async def _forget_message(self, message_id: int) -> None:
        if self.mapping.pop(message_id, None) is not None:
            await self.bot.db.execute("DELETE FROM reaction_messages WHERE message_id = ?", (message_id,))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await self._forget_message(payload.message_id)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        for message_id in payload.message_ids:
            await self._forget_message(message_id)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        for message_id, entries in list(self.mapping.items()):
            for key in [k for k, rid in entries.items() if rid == role.id]:
                await self._remove_entry(message_id, key)

    # ---------- DB + Cache ---------- #

    async def _add_entry(self, message: discord.Message, key: str, raw: str, role: discord.Role,
                         title: str | None = None, description: str | None = None) -> None:
        await self.bot.db.execute(
            """INSERT INTO reaction_messages (message_id, guild_id, channel_id, title, description)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT (message_id) DO NOTHING""",
            (message.id, message.guild.id, message.channel.id, title, description),
        )
        await self.bot.db.execute(
            """INSERT INTO reaction_roles (message_id, emoji, emoji_raw, role_id) VALUES (?, ?, ?, ?)
               ON CONFLICT (message_id, emoji) DO UPDATE SET role_id = excluded.role_id, emoji_raw = excluded.emoji_raw""",
            (message.id, key, raw, role.id),
        )
        self.mapping.setdefault(message.id, {})[key] = role.id

    async def _remove_entry(self, message_id: int, key: str) -> None:
        await self.bot.db.execute("DELETE FROM reaction_roles WHERE message_id = ? AND emoji = ?", (message_id, key))
        entries = self.mapping.get(message_id, {})
        entries.pop(key, None)
        if not entries:
            await self._forget_message(message_id)

    async def _rerender_embed(self, message: discord.Message) -> None:
        """Bei Embeds, die der Bot selbst gepostet hat: Liste 'Emoji → Rolle' neu schreiben."""
        panel = await self.bot.db.fetchone("SELECT title, description FROM reaction_messages WHERE message_id = ?",
                                           (message.id,))
        if panel is None or panel["title"] is None or message.author != self.bot.user:
            return
        rows = await self.bot.db.fetchall("SELECT emoji_raw, role_id FROM reaction_roles WHERE message_id = ?",
                                          (message.id,))
        await message.edit(embed=build_embed(panel["title"], panel["description"],
                                             [(r["emoji_raw"], r["role_id"]) for r in rows]))

    async def _fetch_message(self, interaction: discord.Interaction, ref: str) -> discord.Message | str:
        try:
            channel_id, message_id = parse_message_ref(ref)
        except ValueError:
            return "Das ist kein Nachrichten-Link und keine Nachrichten-ID. (Rechtsklick auf die Nachricht → Link kopieren)"
        channel = interaction.guild.get_channel_or_thread(channel_id) if channel_id else interaction.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
            return "Den Kanal finde ich nicht (oder die Nachricht ist von einem anderen Server)."
        try:
            return await channel.fetch_message(message_id)
        except discord.NotFound:
            return "Nachricht nicht gefunden. Bei einer reinen ID muss der Befehl im selben Kanal laufen – sonst den Link nehmen."
        except discord.Forbidden:
            return f"Ich darf in {channel.mention} keine Nachrichten lesen."

    def _channel_problem(self, channel: discord.abc.GuildChannel) -> str | None:
        perms = channel.permissions_for(channel.guild.me)
        missing = [name for name, ok in (("Reaktionen hinzufügen", perms.add_reactions),
                                         ("Nachrichtenverlauf lesen", perms.read_message_history)) if not ok]
        if missing:
            return f"Mir fehlt in {channel.mention}: {', '.join(missing)}."
        if not channel.guild.me.guild_permissions.manage_roles:
            return "Mir fehlt das Recht 'Rollen verwalten'."
        return None

    # ---------- Commands ---------- #

    @group.command(name="hinzufügen", description="Reaktionsrolle an eine bestehende Nachricht hängen.")
    @app_commands.describe(nachricht="Link zur Nachricht (Rechtsklick → Link kopieren) oder ID im selben Kanal",
                           emoji="z.B. 🎮 oder ein Server-Emoji", rolle="Diese Rolle gibt's beim Klick")
    async def hinzufuegen(self, interaction: discord.Interaction, nachricht: str, emoji: str, rolle: discord.Role):
        if problem := role_problem(rolle):
            return await interaction.response.send_message(f"⛔ {problem}", ephemeral=True)
        await interaction.response.defer(ephemeral=True)

        message = await self._fetch_message(interaction, nachricht)
        if isinstance(message, str):
            return await interaction.followup.send(f"⛔ {message}", ephemeral=True)
        if problem := self._channel_problem(message.channel):
            return await interaction.followup.send(f"⛔ {problem}", ephemeral=True)

        key = emoji_key(emoji)
        entries = self.mapping.get(message.id, {})
        if key not in entries and len(entries) >= MAX_REACTIONS:
            return await interaction.followup.send(f"⛔ Mehr als {MAX_REACTIONS} Reaktionen gehen pro Nachricht nicht.",
                                                   ephemeral=True)
        try:
            await message.add_reaction(emoji.strip())
        except discord.HTTPException:
            return await interaction.followup.send(
                "⛔ Das Emoji kann ich nicht benutzen. Unicode-Emoji oder ein Emoji von **diesem** Server nehmen.",
                ephemeral=True,
            )

        await self._add_entry(message, key, emoji.strip(), rolle)
        await self._rerender_embed(message)
        await interaction.followup.send(f"✅ {emoji} → {rolle.mention} unter {message.jump_url}", ephemeral=True)

    @group.command(name="embed", description="Bot postet ein Embed mit Reaktionen, die Rollen vergeben.")
    @app_commands.describe(
        kanal="Wohin das Embed soll",
        titel="Überschrift",
        rollen="Paare aus Emoji und Rolle, z.B.: 🎮 @Gamer 🎨 @Künstler 🎵 @Musik",
        beschreibung="Text über der Liste (optional)",
    )
    async def embed(self, interaction: discord.Interaction, kanal: discord.TextChannel,
                    titel: app_commands.Range[str, 1, 200], rollen: str,
                    beschreibung: app_commands.Range[str, 1, 2000] | None = None):
        pairs = parse_role_pairs(rollen)
        if not pairs:
            return await interaction.response.send_message(
                "⛔ Keine Paare erkannt. Format: `🎮 @Gamer 🎨 @Künstler` (Rollen mit @ auswählen).", ephemeral=True)
        if len(pairs) > MAX_REACTIONS:
            return await interaction.response.send_message(f"⛔ Maximal {MAX_REACTIONS} Rollen pro Nachricht.",
                                                           ephemeral=True)
        if problem := self._channel_problem(kanal):
            return await interaction.response.send_message(f"⛔ {problem}", ephemeral=True)

        resolved: list[tuple[str, discord.Role]] = []
        for raw, role_id in pairs:
            role = interaction.guild.get_role(role_id)
            if role is None:
                return await interaction.response.send_message(f"⛔ Rolle <@&{role_id}> gibt's nicht.", ephemeral=True)
            if problem := role_problem(role):
                return await interaction.response.send_message(f"⛔ {problem}", ephemeral=True)
            resolved.append((raw, role))

        await interaction.response.defer(ephemeral=True)
        try:
            message = await kanal.send(embed=build_embed(titel, beschreibung, [(e, r.id) for e, r in resolved]))
        except discord.Forbidden:
            return await interaction.followup.send(f"⛔ Ich darf in {kanal.mention} nicht schreiben.", ephemeral=True)

        failed = []
        for raw, role in resolved:
            try:
                await message.add_reaction(raw)
            except discord.HTTPException:
                failed.append(raw)
                continue
            await self._add_entry(message, emoji_key(raw), raw, role, title=titel, description=beschreibung)

        if len(failed) == len(resolved):
            await message.delete()
            return await interaction.followup.send(
                "⛔ Keins der Emojis ging. Nur Unicode-Emojis oder Emojis von diesem Server.", ephemeral=True)
        if failed:
            await self._rerender_embed(message)
        text =f"✅ Embed in {kanal.mention} gepostet: {message.jump_url}"
        if failed:
            text += f"\n⚠️ Diese Emojis gingen nicht (nur Unicode oder Emojis von diesem Server): {' '.join(failed)}"
        await interaction.followup.send(text, ephemeral=True)

    @group.command(name="entfernen", description="Reaktionsrolle von einer Nachricht nehmen.")
    @app_commands.describe(nachricht="Link oder ID der Nachricht", emoji="Welches Emoji raus soll")
    async def entfernen(self, interaction: discord.Interaction, nachricht: str, emoji: str):
        await interaction.response.defer(ephemeral=True)
        message = await self._fetch_message(interaction, nachricht)
        if isinstance(message, str):
            return await interaction.followup.send(f"⛔ {message}", ephemeral=True)
        key = emoji_key(emoji)
        if key not in self.mapping.get(message.id, {}):
            return await interaction.followup.send("⛔ An dieser Nachricht hängt mit dem Emoji keine Rolle.",
                                                   ephemeral=True)
        await self._remove_entry(message.id, key)
        try:
            await message.remove_reaction(emoji.strip(), interaction.guild.me)
        except discord.HTTPException:
            pass
        if message.id in self.mapping:
            await self._rerender_embed(message)
        await interaction.followup.send(f"✅ {emoji} vergibt unter dieser Nachricht keine Rolle mehr.", ephemeral=True)

    @group.command(name="liste", description="Alle Reaktionsrollen auf diesem Server.")
    async def liste(self, interaction: discord.Interaction):
        rows = await self.bot.db.fetchall(
            """SELECT m.message_id, m.channel_id, r.emoji_raw, r.role_id
               FROM reaction_messages m JOIN reaction_roles r USING (message_id)
               WHERE m.guild_id = ? ORDER BY m.message_id, r.emoji_raw""",
            (interaction.guild_id,),
        )
        if not rows:
            return await interaction.response.send_message("Noch keine Reaktionsrollen. → `/reaktionsrolle embed`",
                                                           ephemeral=True)
        blocks: dict[int, list[str]] = {}
        channels: dict[int, int] = {}
        for row in rows:
            blocks.setdefault(row["message_id"], []).append(f"{row['emoji_raw']} → <@&{row['role_id']}>")
            channels[row["message_id"]] = row["channel_id"]
        embed = discord.Embed(title="🎭 Reaktionsrollen", color=discord.Color.blurple())
        for message_id, lines in list(blocks.items())[:25]:
            link = f"https://discord.com/channels/{interaction.guild_id}/{channels[message_id]}/{message_id}"
            embed.add_field(name=f"Nachricht {message_id}", value=f"[zur Nachricht]({link})\n" + "\n".join(lines)[:950],
                            inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


def build_embed(title: str, description: str | None, entries: list[tuple[str, int]]) -> discord.Embed:
    lines = [description, ""] if description else []
    lines += [f"{raw} → <@&{role_id}>" for raw, role_id in entries]
    lines += ["", "_Reagiere mit dem Emoji, um die Rolle zu bekommen. Reaktion entfernen = Rolle weg._"]
    return discord.Embed(title=title, description="\n".join(lines), color=discord.Color.blurple())


async def setup(bot: LunasBot) -> None:
    await bot.add_cog(ReactionRoles(bot))
