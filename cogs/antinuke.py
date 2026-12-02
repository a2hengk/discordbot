"""Anti-Nuke: Schutz, wenn ein (gehackter) Admin/Mod oder ein Bot den Server zerlegt.

Hört auf Discords Audit-Log (Event "audit_log_entry_create"). Wer in kurzer Zeit zu viele
zerstörerische Aktionen macht – Kanäle/Rollen löschen oder massenhaft anlegen, bannen, kicken,
Webhooks erstellen, Bots hinzufügen, Mitglieder prunen –, wird sofort gestoppt:

  aktion "rollen"  → alle Rollen weg, die der Bot entfernen kann (Standard)
  aktion "kick"    → rauswerfen
  aktion "ban"     → bannen
  Bots werden immer gekickt (ihre Bot-Rolle kann man nicht entfernen).

Danach Alarm im Mod-Log mit Ping an den Server-Owner.

Ausgenommen: Server-Owner, der Bot selbst, und vertrauenswürdige User (/antinuke vertrauen).
Einstellungen ändern darf NUR der Server-Owner – sonst könnte ein gehackter Admin den Schutz
einfach vorher abschalten.

Voraussetzungen: Bot braucht "Audit-Log anzeigen", und seine Rolle muss über den Rollen
der Leute stehen, die er stoppen soll.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque

import discord
from discord import app_commands
from discord.ext import commands

from core.bot import LunasBot
from core.cases import create_case

A = discord.AuditLogAction
WATCHED: dict[discord.AuditLogAction, str] = {
    A.channel_delete: "Kanal gelöscht",
    A.channel_create: "Kanal erstellt",
    A.role_delete: "Rolle gelöscht",
    A.role_create: "Rolle erstellt",
    A.ban: "Bann",
    A.kick: "Kick",
    A.member_prune: "Mitglieder gepruned",
    A.webhook_create: "Webhook erstellt",
    A.bot_add: "Bot hinzugefügt",
}
DEFAULTS = {"enabled": False, "limit": 5, "seconds": 60, "action": "rollen", "trusted": []}
ACTIONS = {"rollen": "Alle Rollen entfernen", "kick": "Kicken", "ban": "Bannen"}


class NukeTracker:
    """Zählt Aktionen pro (Server, User) in einem gleitenden Zeitfenster."""

    def __init__(self) -> None:
        self.events: dict[tuple[int, int], deque[tuple[float, str]]] = defaultdict(deque)

    def hit(self, guild_id: int, user_id: int, label: str, now: float, limit: int,
            window: float) -> list[str] | None:
        """Merkt sich die Aktion. Grenze erreicht → Liste der Aktionen (und Zähler zurücksetzen), sonst None."""
        events = self.events[(guild_id, user_id)]
        events.append((now, label))
        while events and now - events[0][0] > window:
            events.popleft()
        if len(events) < limit:
            return None
        labels = [lbl for _, lbl in events]
        events.clear()
        return labels


def summarize(labels: list[str]) -> str:
    counts: dict[str, int] = {}
    for label in labels:
        counts[label] = counts.get(label, 0) + 1
    return ", ".join(f"{n}× {label}" for label, n in counts.items())


class AntiNuke(commands.Cog):
    group = app_commands.Group(name="antinuke", description="Schutz gegen gehackte Admins und böse Bots",
                               guild_only=True, default_permissions=discord.Permissions(administrator=True))

    def __init__(self, bot: LunasBot):
        self.bot = bot
        self.tracker = NukeTracker()

    def config(self, guild_id: int) -> dict:
        return {**DEFAULTS, **self.bot.storage.get(guild_id, "antinuke", {})}

    # ---------- Erkennen ---------- #

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        label = WATCHED.get(entry.action)
        guild = entry.guild
        if label is None or entry.user_id is None:
            return
        cfg = self.config(guild.id)
        if not cfg["enabled"]:
            return
        if entry.user_id in (guild.owner_id, self.bot.user.id) or entry.user_id in cfg["trusted"]:
            return
        labels = self.tracker.hit(guild.id, entry.user_id, label, time.monotonic(), cfg["limit"], cfg["seconds"])
        if labels:
            await self.stop_nuker(guild, entry.user_id, labels, cfg)

    async def stop_nuker(self, guild: discord.Guild, user_id: int, labels: list[str], cfg: dict) -> None:
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.HTTPException:
                member = None

        what = summarize(labels)
        reason = f"Anti-Nuke: {what} in {cfg['seconds']}s"
        result: str
        if member is None:
            result = "⚠️ User ist nicht mehr auf dem Server – nichts zu tun."
        elif member.top_role >= guild.me.top_role:
            result = ("⛔ **Ich konnte nichts tun** – seine höchste Rolle steht über meiner. "
                      "Schieb meine Rolle ganz nach oben (direkt unter den Owner)!")
        else:
            result = await self._punish(member, cfg["action"], reason)
            await create_case(self.bot, guild, member, guild.me, "antinuke", f"{reason}\n{result}")

        embed = discord.Embed(
            title="☢️ Anti-Nuke ausgelöst",
            description=f"<@{user_id}> hat in {cfg['seconds']} Sekunden zu viel kaputtgemacht:\n**{what}**\n\n{result}",
            color=discord.Color.dark_red(),
        )
        embed.set_footer(text=f"User-ID: {user_id} · Prüfe das Discord-Audit-Log und stelle Gelöschtes ggf. wieder her.")
        await self.bot.modlog(guild, embed, content=f"<@{guild.owner_id}> 🚨")

    async def _punish(self, member: discord.Member, action: str, reason: str) -> str:
        try:
            if action == "ban":
                await member.ban(reason=reason, delete_message_seconds=0)
                return "🔨 Gebannt."
            if action == "kick" or member.bot:
                await member.kick(reason=reason)
                return "👢 Gekickt."
            removable = [r for r in member.roles if not r.is_default() and not r.managed and r < member.guild.me.top_role]
            await member.remove_roles(*removable, reason=reason)
            return f"🧹 {len(removable)} Rollen entfernt: {' '.join(r.mention for r in removable)[:800] or '—'}"
        except discord.HTTPException as e:
            return f"⚠️ Hat nicht geklappt ({e.text or e.status}). Bitte sofort selbst eingreifen!"

    # ---------- Commands ---------- #

    async def _owner_only(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != interaction.guild.owner_id:
            await interaction.response.send_message("⛔ Anti-Nuke darf nur der Server-Owner ändern.", ephemeral=True)
            return False
        return True

    @group.command(name="einstellen", description="Anti-Nuke konfigurieren (nur Server-Owner).")
    @app_commands.describe(aktiv="Anti-Nuke an/aus", limit="So viele Aktionen …",
                           sekunden="… in so vielen Sekunden = Nuke", aktion="Was mit dem Täter passiert")
    @app_commands.choices(aktion=[app_commands.Choice(name=desc, value=key) for key, desc in ACTIONS.items()])
    async def einstellen(self, interaction: discord.Interaction, aktiv: bool | None = None,
                         limit: app_commands.Range[int, 2, 50] | None = None,
                         sekunden: app_commands.Range[int, 5, 600] | None = None,
                         aktion: str | None = None):
        if not await self._owner_only(interaction):
            return
        cfg = self.config(interaction.guild_id)
        for key, value in (("enabled", aktiv), ("limit", limit), ("seconds", sekunden), ("action", aktion)):
            if value is not None:
                cfg[key] = value
        await self.bot.storage.set(interaction.guild_id, "antinuke", cfg)
        await interaction.response.send_message(embed=self.status_embed(interaction.guild), ephemeral=True)

    @group.command(name="vertrauen", description="User vom Anti-Nuke ausnehmen oder wieder aufnehmen (nur Server-Owner).")
    async def vertrauen(self, interaction: discord.Interaction, user: discord.User, vertrauen: bool):
        if not await self._owner_only(interaction):
            return
        cfg = self.config(interaction.guild_id)
        trusted = set(cfg["trusted"])
        trusted.add(user.id) if vertrauen else trusted.discard(user.id)
        cfg["trusted"] = sorted(trusted)
        await self.bot.storage.set(interaction.guild_id, "antinuke", cfg)
        text = f"✅ {user.mention} wird {'ignoriert' if vertrauen else 'wieder überwacht'}."
        await interaction.response.send_message(text, ephemeral=True)

    @group.command(name="status", description="Anti-Nuke-Einstellungen anzeigen.")
    async def status(self, interaction: discord.Interaction):
        await interaction.response.send_message(embed=self.status_embed(interaction.guild), ephemeral=True)

    def status_embed(self, guild: discord.Guild) -> discord.Embed:
        cfg = self.config(guild.id)
        embed = discord.Embed(title="☢️ Anti-Nuke", color=discord.Color.dark_red())
        embed.add_field(name="Status", value="🟢 an" if cfg["enabled"] else "⚫ aus")
        embed.add_field(name="Auslöser", value=f"{cfg['limit']} Aktionen / {cfg['seconds']}s")
        embed.add_field(name="Strafe", value=ACTIONS.get(cfg["action"], cfg["action"]))
        embed.add_field(name="Überwacht", value=", ".join(WATCHED.values()), inline=False)
        embed.add_field(name="Vertrauenswürdig", inline=False,
                        value=" ".join(f"<@{uid}>" for uid in cfg["trusted"])[:1024] or "— (nur Owner + Bot)")
        problems = []
        if not guild.me.guild_permissions.view_audit_log:
            problems.append("Mir fehlt 'Audit-Log anzeigen' – so sehe ich nichts!")
        top = max((r for r in guild.roles if r.permissions.administrator and not r.managed),
                  default=None, key=lambda r: r.position)
        if top and top >= guild.me.top_role:
            problems.append(f"Rolle @{top.name} (Admin) steht über mir – deren Mitglieder kann ich nicht stoppen.")
        if problems:
            embed.set_footer(text="⚠️ " + " ".join(problems))
        return embed


async def setup(bot: LunasBot) -> None:
    await bot.add_cog(AntiNuke(bot))
