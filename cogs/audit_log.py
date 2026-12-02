"""Audit-Log: Joins, Leaves, Nachrichten, Rollen, Nicknames, Kanäle, Voice – und manuelle Strafen.

Alles, was über Discords eigenes Audit-Log kommt (Event "audit_log_entry_create"), hat den
Verursacher mit drin ("von @Mod"). Dafür braucht der Bot das Recht "Audit-Log anzeigen".

Aktionen, die der Bot selbst macht (Reaktionsrollen, Autorole, Lockdown, /ban …), werden hier
übersprungen – die stehen schon im Mod-Log bzw. wären nur Rauschen.

Banns, Kicks und Timeouts, die ein Mod direkt in Discord (Rechtsklick → Bannen) vergibt,
werden zu normalen Mod-Fällen (#ID) – tauchen also auch in /verlauf auf.
"""

from __future__ import annotations

import difflib
from datetime import datetime

import discord
from discord.ext import commands

from core.bot import LunasBot
from core.cases import create_case

FIELD_LIMIT = 1024
A = discord.AuditLogAction

# Kanal-/Rollen-Eigenschaften, die im Log lesbar angezeigt werden (Rest wird ignoriert, z.B. position)
FRIENDLY_ATTRS = {
    "name": "Name", "topic": "Thema", "nsfw": "NSFW", "slowmode_delay": "Slowmode (s)",
    "bitrate": "Bitrate", "user_limit": "User-Limit", "type": "Typ", "color": "Farbe",
    "colour": "Farbe", "hoist": "Separat anzeigen", "mentionable": "Erwähnbar", "permissions": "Rechte",
    "default_auto_archive_duration": "Auto-Archiv",
}


def truncate(text: str, limit: int = FIELD_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def word_diff(before: str, after: str) -> str:
    """Markiert Änderungen inline: ~~entfernt~~ und **neu**."""
    a, b = before.split(), after.split()
    parts: list[str] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b).get_opcodes():
        if op == "equal":
            parts.append(" ".join(a[i1:i2]))
        if op in ("delete", "replace"):
            parts.append(f"~~{' '.join(a[i1:i2])}~~")
        if op in ("insert", "replace"):
            parts.append(f"**{' '.join(b[j1:j2])}**")
    return " ".join(parts)


def diff_attrs(before: discord.AuditLogDiff, after: discord.AuditLogDiff) -> list[str]:
    """Lesbare Liste der geänderten Eigenschaften: 'Name: alt → neu'."""
    old, new = dict(iter(before)), dict(iter(after))
    lines = []
    for attr, label in FRIENDLY_ATTRS.items():
        if attr not in old and attr not in new:
            continue
        a, b = old.get(attr), new.get(attr)
        if a == b:
            continue
        if attr == "permissions":
            lines.append(f"{label}: geändert")
        else:
            lines.append(f"{label}: `{a if a not in (None, '') else '—'}` → `{b if b not in (None, '') else '—'}`")
    return lines


def voice_change(before: discord.VoiceState, after: discord.VoiceState) -> tuple[str, str] | None:
    """(Titel, Beschreibung) für einen Voice-Wechsel oder None, wenn nur Mute/Stream o.ä. geändert wurde."""
    if before.channel == after.channel:
        return None
    if before.channel is None:
        return "🔊 Voice beigetreten", f"→ {after.channel.mention}"
    if after.channel is None:
        return "🔇 Voice verlassen", f"← {before.channel.mention}"
    return "🔀 Voice gewechselt", f"{before.channel.mention} → {after.channel.mention}"


class AuditLog(commands.Cog):
    def __init__(self, bot: LunasBot):
        self.bot = bot

    async def send(self, guild: discord.Guild | None, embed: discord.Embed) -> None:
        if guild is not None:
            await self.bot.auditlog(guild, embed)

    @staticmethod
    def _user_embed(title: str, user: discord.abc.User, color: discord.Color, description: str = "") -> discord.Embed:
        embed = discord.Embed(title=title, description=description, color=color)
        embed.set_author(name=str(user), icon_url=user.display_avatar.url)
        embed.set_footer(text=f"User-ID: {user.id}")
        return embed

    # ---------- Mitglieder & Nachrichten ---------- #

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        created = discord.utils.format_dt(member.created_at, "R")
        embed = self._user_embed("👋 Beigetreten", member, discord.Color.green(),
                                 f"{member.mention} – Account erstellt {created}")
        await self.send(member.guild, embed)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        embed = self._user_embed("🚪 Verlassen", member, discord.Color.red(), member.mention)
        await self.send(member.guild, embed)

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if message.id in self.bot.suppressed_deletes:  # vom Automod gelöscht → steht schon im Mod-Log
            self.bot.suppressed_deletes.discard(message.id)
            return
        if message.guild is None or message.author.bot or (not message.content and not message.attachments):
            return
        embed = self._user_embed("🗑️ Nachricht gelöscht", message.author, discord.Color.orange(),
                                 f"in {message.channel.mention}")
        if message.content:
            embed.add_field(name="Inhalt", value=truncate(message.content), inline=False)
        if message.attachments:
            names = "\n".join(a.filename for a in message.attachments)
            embed.add_field(name="Anhänge", value=truncate(names), inline=False)
        await self.send(message.guild, embed)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if before.guild is None or before.author.bot or before.content == after.content:
            return
        embed = self._user_embed("✏️ Nachricht bearbeitet", before.author, discord.Color.blue(),
                                 f"in {before.channel.mention} · [zur Nachricht]({after.jump_url})")
        embed.add_field(name="Änderung", value=truncate(word_diff(before.content, after.content)), inline=False)
        await self.send(before.guild, embed)

    # ---------- Voice ---------- #

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState,
                                    after: discord.VoiceState):
        if member.bot or (change := voice_change(before, after)) is None:
            return
        title, description = change
        embed = self._user_embed(title, member, discord.Color.teal(), f"{member.mention} {description}")
        await self.send(member.guild, embed)

    # ---------- Discord-Audit-Log (mit Verursacher) ---------- #

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        if entry.user_id is None or entry.user_id == self.bot.user.id:
            return  # vom Bot selbst → steht schon im Mod-Log oder ist Rauschen (Reaktionsrollen …)
        handler = {
            A.member_role_update: self._member_roles,
            A.member_update: self._member_update,
            A.ban: self._manual_case,
            A.unban: self._manual_case,
            A.kick: self._manual_case,
            A.channel_create: self._channel,
            A.channel_delete: self._channel,
            A.channel_update: self._channel,
            A.overwrite_create: self._overwrite,
            A.overwrite_update: self._overwrite,
            A.overwrite_delete: self._overwrite,
            A.role_create: self._role,
            A.role_delete: self._role,
            A.role_update: self._role,
        }.get(entry.action)
        if handler is not None:
            await handler(entry)

    async def _target_user(self, entry: discord.AuditLogEntry) -> discord.abc.User | None:
        target = entry.target
        if isinstance(target, (discord.Member, discord.User)):
            return target
        if target is None or not getattr(target, "id", None):
            return None
        try:
            return await self.bot.fetch_user(target.id)
        except discord.HTTPException:
            return None

    @staticmethod
    def _by(entry: discord.AuditLogEntry) -> str:
        text = f"von <@{entry.user_id}>"
        if entry.reason:
            text += f"\n**Grund:** {truncate(entry.reason, 300)}"
        return text

    async def _member_roles(self, entry: discord.AuditLogEntry):
        user = await self._target_user(entry)
        if user is None:
            return
        added = getattr(entry.changes.after, "roles", None) or []
        removed = getattr(entry.changes.before, "roles", None) or []
        if not added and not removed:
            return
        embed = self._user_embed("🎭 Rollen geändert", user, discord.Color.blurple(), f"{user.mention} · {self._by(entry)}")
        if added:
            embed.add_field(name="➕ Bekommen", value=truncate(" ".join(f"<@&{r.id}>" for r in added)))
        if removed:
            embed.add_field(name="➖ Entfernt", value=truncate(" ".join(f"<@&{r.id}>" for r in removed)))
        await self.send(entry.guild, embed)

    async def _member_update(self, entry: discord.AuditLogEntry):
        before, after = entry.changes.before, entry.changes.after
        user = await self._target_user(entry)
        if user is None:
            return

        if hasattr(after, "nick") or hasattr(before, "nick"):
            old, new = getattr(before, "nick", None), getattr(after, "nick", None)
            who = "selbst" if entry.user_id == user.id else f"von <@{entry.user_id}>"
            embed = self._user_embed("📝 Nickname geändert", user, discord.Color.blue(),
                                     f"{user.mention} · {who}\n`{old or user.name}` → `{new or user.name}`")
            await self.send(entry.guild, embed)

        # Timeout direkt in Discord vergeben/aufgehoben → als Mod-Fall speichern
        if hasattr(after, "timed_out_until") or hasattr(before, "timed_out_until"):
            until: datetime | None = getattr(after, "timed_out_until", None)
            if until and until > discord.utils.utcnow():
                seconds = int((until - discord.utils.utcnow()).total_seconds())
                await self._case(entry, user, "timeout", seconds)
            elif getattr(before, "timed_out_until", None):
                await self._case(entry, user, "untimeout")

    async def _manual_case(self, entry: discord.AuditLogEntry):
        user = await self._target_user(entry)
        if user is not None:
            action = {A.ban: "ban", A.unban: "unban", A.kick: "kick"}[entry.action]
            await self._case(entry, user, action)

    async def _case(self, entry: discord.AuditLogEntry, user: discord.abc.User, action: str,
                    seconds: int | None = None) -> None:
        moderator = entry.user
        if moderator is None:
            try:
                moderator = await self.bot.fetch_user(entry.user_id)
            except discord.HTTPException:
                return
        reason = (entry.reason or "—") + " _(direkt in Discord)_"
        await create_case(self.bot, entry.guild, user, moderator, action, reason, seconds)

    async def _channel(self, entry: discord.AuditLogEntry):
        target = entry.target
        if entry.action == A.channel_delete:
            name = getattr(entry.changes.before, "name", None) or getattr(target, "name", "?")
            title, color, where = "🗑️ Kanal gelöscht", discord.Color.red(), f"`#{name}`"
        else:
            title = "➕ Kanal erstellt" if entry.action == A.channel_create else "🛠️ Kanal geändert"
            color = discord.Color.green() if entry.action == A.channel_create else discord.Color.blue()
            where = f"<#{target.id}>" if target else "?"
        changes = diff_attrs(entry.changes.before, entry.changes.after)
        if entry.action == A.channel_update and not changes:
            return  # z.B. nur Position verschoben → Rauschen
        embed = discord.Embed(title=title, color=color, description=f"{where} · {self._by(entry)}")
        if changes and entry.action != A.channel_delete:
            embed.add_field(name="Änderungen", value=truncate("\n".join(changes)), inline=False)
        await self.send(entry.guild, embed)

    async def _overwrite(self, entry: discord.AuditLogEntry):
        target = entry.target
        extra = entry.extra  # Rolle oder Member, für den die Rechte gelten
        who = getattr(extra, "mention", None) or (f"<@&{extra.id}>" if extra is not None else "?")
        verb = {A.overwrite_create: "hinzugefügt", A.overwrite_update: "geändert",
                A.overwrite_delete: "entfernt"}[entry.action]
        embed = discord.Embed(title="🔐 Kanalrechte " + verb, color=discord.Color.dark_blue(),
                              description=f"<#{target.id}> für {who} · {self._by(entry)}")
        await self.send(entry.guild, embed)

    async def _role(self, entry: discord.AuditLogEntry):
        target = entry.target
        if entry.action == A.role_delete:
            name = getattr(entry.changes.before, "name", None) or "?"
            title, color, what = "🗑️ Rolle gelöscht", discord.Color.red(), f"`@{name}`"
        else:
            title = "➕ Rolle erstellt" if entry.action == A.role_create else "🛠️ Rolle geändert"
            color = discord.Color.green() if entry.action == A.role_create else discord.Color.blue()
            what = f"<@&{target.id}>" if target else "?"
        changes = diff_attrs(entry.changes.before, entry.changes.after)
        if entry.action == A.role_update and not changes:
            return
        embed = discord.Embed(title=title, color=color, description=f"{what} · {self._by(entry)}")
        if changes and entry.action != A.role_delete:
            embed.add_field(name="Änderungen", value=truncate("\n".join(changes)), inline=False)
        await self.send(entry.guild, embed)


async def setup(bot: LunasBot) -> None:
    await bot.add_cog(AuditLog(bot))
