"""Ticket-System mit Panel, Beanspruchen, Schließen und Archiv-Transkript.

- Offene Tickets liegen in der Tabelle `tickets` (früher als JSON in den Server-Einstellungen –
  wird beim Start automatisch übernommen).
- Ticket-Arten sind pro Server einstellbar: /tickettyp hinzufügen | entfernen | liste.
  Gepostete Panels werden bei Änderungen automatisch aktualisiert.
- Buttons sind persistent (custom_id) → funktionieren auch nach einem Neustart.
- Verlauf wird beim Schließen als .txt ins Archiv gelegt.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time

import discord
from discord import app_commands
from discord.ext import commands

from core.bot import LunasBot

log = logging.getLogger(__name__)

DEFAULT_TYPES = [
    {"key": "general", "label": "Allgemeine Anfrage", "emoji": "💬"},
    {"key": "tech", "label": "Technische Unterstützung", "emoji": "🛠️"},
]
MAX_TYPES = 10
STYLES = (discord.ButtonStyle.primary, discord.ButtonStyle.secondary)


async def _deny(interaction: discord.Interaction, msg: str) -> None:
    await interaction.response.send_message(msg, ephemeral=True)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")[:40] or "user"


def looks_like_emoji(text: str) -> bool:
    """Grober Check: Server-Emoji <:name:id> oder Unicode ohne normale Buchstaben/Ziffern."""
    if re.fullmatch(r"<a?:\w+:\d+>", text):
        return True
    return bool(text) and len(text) <= 16 and not any(c.isascii() and c.isalnum() for c in text)


class Tickets(commands.Cog):
    types_group = app_commands.Group(name="tickettyp", description="Ticket-Arten im Panel verwalten",
                                     guild_only=True, default_permissions=discord.Permissions(manage_guild=True))

    def __init__(self, bot: LunasBot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(OpenTicketButton)
        self.bot.add_view(TicketControlView(self))
        await self._import_legacy()

    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(OpenTicketButton)

    async def _import_legacy(self) -> None:
        """Alte Tickets aus guild_settings['tickets'] (JSON) in die eigene Tabelle übernehmen."""
        storage = self.bot.storage
        for guild_id in storage.guild_ids():
            legacy = storage.get(guild_id, "tickets")
            if not legacy:
                continue
            await self.bot.db.executemany(
                """INSERT OR IGNORE INTO tickets (channel_id, guild_id, creator_id, type_label, claimed_by, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [(int(cid), guild_id, t["creator"], t.get("type", "Ticket"), t.get("claimed_by"), int(time.time()))
                 for cid, t in legacy.items()],
            )
            await storage.set(guild_id, "tickets", None)
            log.info("%d alte Tickets von Server %s übernommen", len(legacy), guild_id)

    # ---------- State-Helfer ---------- #

    def types(self, guild_id: int) -> list[dict]:
        return self.bot.storage.get(guild_id, "ticket_types", DEFAULT_TYPES)

    async def ticket_for_channel(self, channel_id: int):
        return await self.bot.db.fetchone("SELECT * FROM tickets WHERE channel_id = ?", (channel_id,))

    async def open_ticket_of(self, guild: discord.Guild, user_id: int) -> discord.TextChannel | None:
        rows = await self.bot.db.fetchall("SELECT channel_id FROM tickets WHERE guild_id = ? AND creator_id = ?",
                                          (guild.id, user_id))
        for row in rows:
            if channel := guild.get_channel(row["channel_id"]):
                return channel
            # Kanal existiert nicht mehr (Bot war offline, als er gelöscht wurde) → aufräumen
            await self.bot.db.execute("DELETE FROM tickets WHERE channel_id = ?", (row["channel_id"],))
        return None

    def is_staff(self, member: discord.Member) -> bool:
        role_id = self.bot.storage.get(member.guild.id, "ticket_support_role")
        return member.guild_permissions.manage_channels or any(r.id == role_id for r in member.roles)

    # ---------- Panel ---------- #

    def panel_message(self, guild_id: int) -> tuple[discord.Embed, discord.ui.View]:
        embed = discord.Embed(
            title="🎫 Support-Tickets",
            description="Wähle eine Ticket-Art aus und ein privater Support-Kanal wird für dich erstellt.",
            color=discord.Color.blue(),
        )
        embed.set_footer(text="Support-Team")
        view = discord.ui.View(timeout=None)
        for i, t in enumerate(self.types(guild_id)):
            view.add_item(OpenTicketButton(t["key"], t["label"], t.get("emoji"), STYLES[i % 2]))
        return embed, view

    async def refresh_panels(self, guild: discord.Guild) -> int:
        """Alle geposteten Panels mit den aktuellen Ticket-Arten neu zeichnen."""
        panels = self.bot.storage.get(guild.id, "ticket_panels", [])
        alive, updated = [], 0
        embed, view = self.panel_message(guild.id)
        for channel_id, message_id in panels:
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, discord.TextChannel):
                continue
            try:
                await channel.get_partial_message(message_id).edit(embed=embed, view=view)
                updated += 1
                alive.append([channel_id, message_id])
            except discord.NotFound:
                continue
            except discord.HTTPException:
                alive.append([channel_id, message_id])
        await self.bot.storage.set(guild.id, "ticket_panels", alive)
        return updated

    @app_commands.command(name="ticketpanel", description="Postet das Ticket-Panel in einen Kanal.")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True, manage_roles=True)
    async def ticketpanel(self, interaction: discord.Interaction, kanal: discord.TextChannel):
        embed, view = self.panel_message(interaction.guild_id)
        try:
            message = await kanal.send(embed=embed, view=view)
        except discord.Forbidden:
            return await _deny(interaction, f"⛔ Ich darf in {kanal.mention} nicht schreiben.")
        panels = list(self.bot.storage.get(interaction.guild_id, "ticket_panels", []))
        panels.append([kanal.id, message.id])
        await self.bot.storage.set(interaction.guild_id, "ticket_panels", panels)
        await interaction.response.send_message(f"✅ Panel in {kanal.mention} gepostet.", ephemeral=True)

    # ---------- /tickettyp ---------- #

    @types_group.command(name="hinzufügen", description="Neue Ticket-Art (Button im Panel).")
    @app_commands.describe(name="Text auf dem Button, z.B. 'Entbannungsantrag'", emoji="z.B. 📝")
    async def typ_hinzufuegen(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 60],
                              emoji: str | None = None):
        types = list(self.types(interaction.guild_id))
        key = slug(name)[:20]
        if any(t["key"] == key for t in types):
            return await _deny(interaction, "⚠️ Eine Ticket-Art mit dem Namen gibt's schon.")
        if len(types) >= MAX_TYPES:
            return await _deny(interaction, f"⛔ Maximal {MAX_TYPES} Ticket-Arten.")
        if emoji:
            emoji = emoji.strip()
            if not looks_like_emoji(emoji):
                return await _deny(interaction, "⛔ Das ist kein gültiges Emoji (Unicode-Emoji oder Server-Emoji).")
        types.append({"key": key, "label": name, "emoji": emoji})
        await self.bot.storage.set(interaction.guild_id, "ticket_types", types)
        await interaction.response.defer(ephemeral=True)
        updated = await self.refresh_panels(interaction.guild)
        await interaction.followup.send(f"✅ Ticket-Art **{name}** hinzugefügt ({updated} Panel(s) aktualisiert).",
                                        ephemeral=True)

    async def type_autocomplete(self, interaction: discord.Interaction, current: str):
        return [app_commands.Choice(name=t["label"], value=t["key"])
                for t in self.types(interaction.guild_id) if current.lower() in t["label"].lower()][:25]

    @types_group.command(name="entfernen", description="Ticket-Art aus dem Panel nehmen (offene Tickets bleiben).")
    @app_commands.autocomplete(name=type_autocomplete)
    async def typ_entfernen(self, interaction: discord.Interaction, name: str):
        types = list(self.types(interaction.guild_id))
        remaining = [t for t in types if t["key"] != name]
        if len(remaining) == len(types):
            return await _deny(interaction, "⛔ Diese Ticket-Art gibt's nicht.")
        if not remaining:
            return await _deny(interaction, "⛔ Mindestens eine Ticket-Art muss bleiben.")
        await self.bot.storage.set(interaction.guild_id, "ticket_types", remaining)
        await interaction.response.defer(ephemeral=True)
        updated = await self.refresh_panels(interaction.guild)
        await interaction.followup.send(f"✅ Entfernt ({updated} Panel(s) aktualisiert).", ephemeral=True)

    @types_group.command(name="liste", description="Alle Ticket-Arten anzeigen.")
    async def typ_liste(self, interaction: discord.Interaction):
        lines = [f"{t.get('emoji') or '•'} {t['label']}" for t in self.types(interaction.guild_id)]
        await interaction.response.send_message("**Ticket-Arten:**\n" + "\n".join(lines), ephemeral=True)

    # ---------- Events ---------- #

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        # Ticket-Kanal manuell gelöscht → Eintrag aufräumen, sonst ist der User "für immer" blockiert
        await self.bot.db.execute("DELETE FROM tickets WHERE channel_id = ?", (channel.id,))

    # ---------- Aktionen (von den Buttons aufgerufen) ---------- #

    async def open_ticket(self, interaction: discord.Interaction, type_key: str) -> None:
        guild, user = interaction.guild, interaction.user
        ticket_type = next((t for t in self.types(guild.id) if t["key"] == type_key), None)
        if ticket_type is None:
            return await _deny(interaction, "⚠️ Diese Ticket-Art gibt's nicht mehr.")
        label = ticket_type["label"]

        if existing := await self.open_ticket_of(guild, user.id):
            return await _deny(interaction, f"⚠️ Du hast schon ein offenes Ticket: {existing.mention}")

        await interaction.response.defer(ephemeral=True, thinking=True)

        storage = self.bot.storage
        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, attach_files=True, read_message_history=True
            ),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, manage_channels=True, read_message_history=True
            ),
        }
        if (role_id := storage.get(guild.id, "ticket_support_role")) and (role := guild.get_role(role_id)):
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )
        category = guild.get_channel(storage.get(guild.id, "ticket_category") or 0)

        channel = await guild.create_text_channel(
            name=f"ticket-{slug(user.name)}-{type_key}",
            topic=f"{label} von {user.display_name}",
            overwrites=overwrites,
            category=category if isinstance(category, discord.CategoryChannel) else None,
            reason=f"Ticket von {user}",
        )
        await self.bot.db.execute(
            "INSERT INTO tickets (channel_id, guild_id, creator_id, type_label, created_at) VALUES (?, ?, ?, ?, ?)",
            (channel.id, guild.id, user.id, label, int(time.time())),
        )

        embed = discord.Embed(
            title=label,
            description=f"Hallo {user.mention}, beschreib dein Anliegen – das Support-Team meldet sich hier.",
            color=discord.Color.green(),
        )
        embed.set_footer(text="Klicke auf 'Schließen', wenn alles geklärt ist.")
        await channel.send(content=user.mention, embed=embed, view=TicketControlView(self))
        await interaction.followup.send(f"✅ Ticket erstellt: {channel.mention}", ephemeral=True)

    async def claim_ticket(self, interaction: discord.Interaction) -> None:
        ticket = await self.ticket_for_channel(interaction.channel_id)
        if ticket is None:
            return await _deny(interaction, "Das ist kein aktives Ticket.")
        if interaction.user.id == ticket["creator_id"]:
            return await _deny(interaction, "⚠️ Dein eigenes Ticket kannst du nicht beanspruchen.")
        if not self.is_staff(interaction.user):
            return await _deny(interaction, "⛔ Nur das Support-Team kann Tickets beanspruchen.")
        if ticket["claimed_by"]:
            return await _deny(interaction, f"⚠️ Schon beansprucht von <@{ticket['claimed_by']}>.")

        await self.bot.db.execute("UPDATE tickets SET claimed_by = ? WHERE channel_id = ?",
                                  (interaction.user.id, interaction.channel_id))
        await interaction.response.send_message(f"🎯 {interaction.user.mention} kümmert sich um dieses Ticket.")

    async def close_ticket(self, interaction: discord.Interaction) -> None:
        guild, channel = interaction.guild, interaction.channel
        ticket = await self.ticket_for_channel(channel.id)
        if ticket is None:
            return await _deny(interaction, "Das ist kein aktives Ticket.")
        if interaction.user.id != ticket["creator_id"] and not self.is_staff(interaction.user):
            return await _deny(interaction, "⛔ Nur der Ersteller oder Support kann schließen.")

        # Erst austragen, dann archivieren – sonst archiviert ein Doppelklick zweimal
        await self.bot.db.execute("DELETE FROM tickets WHERE channel_id = ?", (channel.id,))
        await interaction.response.send_message("🔒 Ticket wird archiviert und in 5 Sekunden geschlossen…")

        archive_id = self.bot.storage.get(guild.id, "ticket_archive_channel")
        archive = guild.get_channel(archive_id) if archive_id else None
        if isinstance(archive, discord.TextChannel):
            await self._archive(channel, archive, ticket, closed_by=interaction.user)

        await asyncio.sleep(5)
        await channel.delete(reason=f"Ticket geschlossen von {interaction.user}")

    async def _archive(self, channel: discord.TextChannel, archive: discord.TextChannel, ticket,
                       closed_by: discord.abc.User) -> None:
        lines: list[str] = []
        async for msg in channel.history(limit=None, oldest_first=True):
            stamp = msg.created_at.strftime("%Y-%m-%d %H:%M")
            content = msg.clean_content or ""
            for embed in msg.embeds:
                content += f" [Embed: {embed.title or embed.description or ''}]"
            for att in msg.attachments:
                content += f" [Anhang: {att.url}]"
            lines.append(f"[{stamp}] {msg.author.display_name}: {content.strip()}")

        file = discord.File(io.BytesIO("\n".join(lines).encode("utf-8")), filename=f"{channel.name}.txt")

        embed = discord.Embed(title="📂 Ticket archiviert", color=discord.Color.gold())
        embed.add_field(name="Ticket", value=channel.name)
        embed.add_field(name="Art", value=ticket["type_label"])
        embed.add_field(name="Ersteller", value=f"<@{ticket['creator_id']}>")
        embed.add_field(name="Beansprucht", value=f"<@{ticket['claimed_by']}>" if ticket["claimed_by"] else "—")
        embed.add_field(name="Geschlossen von", value=closed_by.mention)
        embed.add_field(name="Nachrichten", value=str(len(lines)))
        embed.add_field(name="Geöffnet", value=f"<t:{ticket['created_at']}:R>")
        embed.timestamp = discord.utils.utcnow()
        try:
            await archive.send(embed=embed, file=file)
        except discord.HTTPException:
            log.warning("Ticket-Archiv in %s konnte nicht gesendet werden", archive)


# ---------- Buttons ---------- #


class OpenTicketButton(discord.ui.DynamicItem[discord.ui.Button], template=r"ticket:open:(?P<key>[a-z0-9-]+)"):
    """Button im Panel. Die Art steckt in der custom_id → alte Panels (general/tech) laufen weiter."""

    def __init__(self, key: str, label: str | None = None, emoji: str | None = None,
                 style: discord.ButtonStyle = discord.ButtonStyle.primary):
        super().__init__(discord.ui.Button(label=label, emoji=emoji or None, style=style,
                                           custom_id=f"ticket:open:{key}"))
        self.key = key

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(match["key"], item.label, item.emoji, item.style)

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("Tickets")
        if cog is None or interaction.guild is None:
            return await interaction.response.send_message("⚠️ Tickets sind gerade nicht verfügbar.", ephemeral=True)
        await cog.open_ticket(interaction, self.key)


class TicketControlView(discord.ui.View):
    def __init__(self, cog: Tickets):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Beanspruchen", style=discord.ButtonStyle.success, emoji="🎯", custom_id="ticket:claim")
    async def claim(self, interaction: discord.Interaction, _: discord.ui.Button):
        await self.cog.claim_ticket(interaction)

    @discord.ui.button(label="Schließen", style=discord.ButtonStyle.danger, emoji="🔒", custom_id="ticket:close")
    async def close(self, interaction: discord.Interaction, _: discord.ui.Button):
        await self.cog.close_ticket(interaction)


async def setup(bot: LunasBot) -> None:
    await bot.add_cog(Tickets(bot))
