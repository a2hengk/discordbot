"""Anti-Raid + Lockdown. Sitzt als "Türsteher" vor allen Join-Features.

Bei jedem Join:
1. Lockdown aktiv?              → kicken (mit DM)
2. Raid-Modus aktiv?            → kicken (mit DM)
3. Account jünger als X Tage?  → kicken (mit DM) + Mod-Log
4. Zu viele Joins in kurzer Zeit → Raid-Modus für ein paar Minuten + Alarm im Mod-Log
   - Alarm hat Buttons: "Verdächtige kicken" / "Verdächtige bannen" (alle, die im Raid-Fenster kamen)
   - optional: Einladungen für die Dauer des Raid-Modus pausieren (Discord-Funktion, läuft von selbst ab)
   - optional: automatisch Lockdown
5. Alles ok → Event "member_accepted" → Willkommensnachricht + Autorole

/lockdown an  sperrt das Schreiben in allen Textkanälen für @everyone, pausiert Einladungen und blockt Joins.
/lockdown aus stellt die vorherigen Kanalrechte exakt wieder her (liegen in der DB).
"""

from __future__ import annotations

import json
import time
from collections import defaultdict, deque
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands

from core.bot import LunasBot
from core.cases import create_case

DEFAULTS = {
    "enabled": False, "joins": 8, "seconds": 10, "min_age_days": 0, "raid_minutes": 10,
    "pause_invites": False, "auto_lockdown": False,
}
LOCK_PERMS = ("send_messages", "send_messages_in_threads", "create_public_threads")
MAX_INVITE_PAUSE = timedelta(hours=24)  # Discord-Limit für pausierte Einladungen


def _perm_to_str(value: bool | None) -> str:
    return {True: "allow", False: "deny", None: "none"}[value]


def _str_to_perm(value: str) -> bool | None:
    return {"allow": True, "deny": False, "none": None}[value]


class AntiRaid(commands.Cog):
    antiraid = app_commands.Group(name="antiraid", description="Schutz gegen Raids und Fake-Accounts",
                                  guild_only=True, default_permissions=discord.Permissions(manage_guild=True))
    lockdown = app_commands.Group(name="lockdown", description="Server dichtmachen",
                                  guild_only=True, default_permissions=discord.Permissions(manage_guild=True))

    def __init__(self, bot: LunasBot):
        self.bot = bot
        self.joins: dict[int, deque[tuple[float, int]]] = defaultdict(deque)
        self.raid_until: dict[int, float] = {}
        self.raid_kicks: dict[int, int] = defaultdict(int)
        self.raid_paused_invites: set[int] = set()

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(RaidActionButton)

    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(RaidActionButton)

    def config(self, guild_id: int) -> dict:
        return {**DEFAULTS, **self.bot.storage.get(guild_id, "antiraid", {})}

    def lockdown_active(self, guild_id: int) -> bool:
        return bool(self.bot.storage.get(guild_id, "lockdown", {}).get("active"))

    def raid_active(self, guild_id: int) -> bool:
        return self.raid_until.get(guild_id, 0) > time.monotonic()

    # ---------- Join-Pipeline ---------- #

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        guild = member.guild
        if member.bot:  # Bots werden von Admins eingeladen, die lassen wir durch
            self.bot.dispatch("member_accepted", member)
            return

        if self.lockdown_active(guild.id):
            await self.reject(member, "Der Server ist gerade im Lockdown. Versuch's später nochmal.")
            return

        cfg = self.config(guild.id)
        if cfg["enabled"]:
            if self.raid_active(guild.id):
                self.raid_kicks[guild.id] += 1
                await self.reject(member, "Gerade läuft ein Raid-Schutz. Versuch's in ein paar Minuten nochmal.")
                return

            age_days = (discord.utils.utcnow() - member.created_at).days
            if cfg["min_age_days"] and age_days < cfg["min_age_days"]:
                reason = f"Account zu neu ({age_days} Tage, mindestens {cfg['min_age_days']} nötig)"
                if await self.reject(member, f"Dein Account ist zu neu für diesen Server ({reason})."):
                    await create_case(self.bot, guild, member, guild.me, "antiraid", reason)
                return

            if await self.track_join(member, cfg):
                return  # dieser Join hat den Raid ausgelöst → kein Willkommen

        self.bot.dispatch("member_accepted", member)

    async def track_join(self, member: discord.Member, cfg: dict) -> bool:
        """Merkt sich den Join. True = damit ist die Raid-Grenze erreicht und der Raid-Modus an."""
        guild, now = member.guild, time.monotonic()
        joins = self.joins[guild.id]
        joins.append((now, member.id))
        while joins and now - joins[0][0] > cfg["seconds"]:
            joins.popleft()
        if len(joins) < cfg["joins"]:
            return False

        suspects = [user_id for _, user_id in joins]
        joins.clear()
        await self.start_raid_mode(guild, suspects, cfg)
        return True

    async def start_raid_mode(self, guild: discord.Guild, suspects: list[int], cfg: dict) -> None:
        self.raid_until[guild.id] = time.monotonic() + cfg["raid_minutes"] * 60
        self.raid_kicks[guild.id] = 0
        event_id = await self.bot.db.execute(
            "INSERT INTO raid_events (guild_id, user_ids, created_at) VALUES (?, ?, ?)",
            (guild.id, json.dumps(suspects), int(time.time())),
        )

        extras = []
        if cfg["pause_invites"]:
            until = discord.utils.utcnow() + min(timedelta(minutes=cfg["raid_minutes"]), MAX_INVITE_PAUSE)
            try:
                await guild.edit(invites_disabled_until=until, reason="Anti-Raid: Raid erkannt")
                self.raid_paused_invites.add(guild.id)
                extras.append(f"⏸️ Einladungen pausiert bis {discord.utils.format_dt(until, 't')}.")
            except discord.HTTPException:
                extras.append("⚠️ Einladungen konnte ich nicht pausieren (Recht 'Server verwalten' fehlt?).")
        if cfg["auto_lockdown"] and not self.lockdown_active(guild.id):
            locked, failed = await self.start_lockdown(guild, "Automatisch: Raid erkannt", guild.me)
            extras.append(f"🔒 Automatischer Lockdown: {locked} Kanäle gesperrt"
                          + (f", {len(failed)} fehlgeschlagen." if failed else "."))

        mentions = " ".join(f"<@{uid}>" for uid in suspects)
        embed = discord.Embed(
            title=f"🚨 Raid erkannt – Raid-Modus aktiv (#{event_id})",
            description=(
                f"**{len(suspects)} Joins in {cfg['seconds']}s.** Neue Joins werden die nächsten "
                f"{cfg['raid_minutes']} Minuten automatisch gekickt.\n"
                + "".join(f"{line}\n" for line in extras)
                + f"\nVerdächtige Accounts (schon drin):\n{mentions[:3000]}"
                + "\n\nMit den Buttons alle auf einmal rauswerfen. Früher beenden: `/antiraid raidmodus-beenden`"
                + ("" if self.lockdown_active(guild.id) else " · Alles dichtmachen: `/lockdown an`")
            ),
            color=discord.Color.dark_red(),
        )
        view = discord.ui.View(timeout=None)
        view.add_item(RaidActionButton(event_id, "kick"))
        view.add_item(RaidActionButton(event_id, "ban"))
        await self.bot.modlog(guild, embed, view=view)

    async def reject(self, member: discord.Member, message: str) -> bool:
        try:
            await member.send(f"🚪 **{member.guild.name}:** {message}")
        except discord.HTTPException:
            pass
        try:
            await member.kick(reason=f"Anti-Raid: {message}")
            return True
        except discord.HTTPException:
            return False

    # ---------- Massenaktion aus dem Raid-Alarm ---------- #

    async def handle_raid_action(self, interaction: discord.Interaction, event_id: int, action: str) -> None:
        guild, mod = interaction.guild, interaction.user
        needed = "ban_members" if action == "ban" else "kick_members"
        if not getattr(interaction.permissions, needed):
            return await interaction.response.send_message("⛔ Dafür fehlen dir die Rechte.", ephemeral=True)
        row = await self.bot.db.fetchone("SELECT user_ids, handled FROM raid_events WHERE id = ? AND guild_id = ?",
                                         (event_id, guild.id))
        if row is None:
            return await interaction.response.send_message("⛔ Diesen Raid kenne ich nicht.", ephemeral=True)
        if row["handled"]:
            return await interaction.response.send_message(f"Schon erledigt: {row['handled']}", ephemeral=True)

        await interaction.response.defer(ephemeral=True, thinking=True)
        # Sofort als erledigt markieren, damit ein zweiter Klick nicht alles doppelt macht
        verb = "gebannt" if action == "ban" else "gekickt"
        await self.bot.db.execute("UPDATE raid_events SET handled = ? WHERE id = ?",
                                  (f"wird {verb} von {mod}", event_id))

        reason = f"Anti-Raid: Massen-{'Bann' if action == 'ban' else 'Kick'} (Raid #{event_id}) von {mod}"
        targets, skipped = [], 0
        for uid in json.loads(row["user_ids"]):
            member = guild.get_member(uid)
            if member is not None and (member.top_role >= guild.me.top_role or
                                       (mod != guild.owner and member.top_role >= mod.top_role)):
                skipped += 1  # z.B. jemand hat dem Account inzwischen eine Mod-Rolle gegeben
                continue
            if member is None and action == "kick":
                continue  # schon weg
            targets.append(member or discord.Object(id=uid))

        done: list[int] = []
        if action == "ban" and targets:
            try:
                result = await guild.bulk_ban(targets, reason=reason, delete_message_seconds=3600)
                done = [u.id for u in result.banned]
            except discord.HTTPException:
                done = []
        else:
            for target in targets:
                try:
                    await target.kick(reason=reason)
                    done.append(target.id)
                except discord.HTTPException:
                    pass

        now = int(time.time())
        await self.bot.db.executemany(
            """INSERT INTO mod_cases (guild_id, user_id, moderator_id, action, reason, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [(guild.id, uid, mod.id, action, reason, now) for uid in done],
        )
        summary = f"{len(done)} {verb} von {mod.mention}" + (f", {skipped} übersprungen (Rolle zu hoch)" if skipped else "")
        await self.bot.db.execute("UPDATE raid_events SET handled = ? WHERE id = ?", (summary, event_id))

        embed = discord.Embed(title=f"🚨 Raid #{event_id}: Massenaktion", description=summary,
                              color=discord.Color.dark_red())
        await self.bot.modlog(guild, embed)
        # Buttons an der Alarm-Nachricht ausgrauen
        if interaction.message is not None:
            view = discord.ui.View(timeout=None)
            for act in ("kick", "ban"):
                button = RaidActionButton(event_id, act)
                button.item.disabled = True
                view.add_item(button)
            try:
                await interaction.message.edit(view=view)
            except discord.HTTPException:
                pass
        await interaction.followup.send(f"✅ {summary}", ephemeral=True)

    # ---------- /antiraid ---------- #

    @antiraid.command(name="einstellen", description="Anti-Raid konfigurieren (nur was du angibst, wird geändert).")
    @app_commands.describe(
        aktiv="Anti-Raid an/aus",
        joins="So viele Joins …",
        sekunden="… in so vielen Sekunden = Raid",
        kontoalter_tage="Accounts jünger als X Tage werden gekickt (0 = aus)",
        raid_minuten="So lange bleibt der Raid-Modus an",
        einladungen_pausieren="Bei Raid alle Einladungslinks für die Raid-Dauer pausieren",
        auto_lockdown="Bei Raid automatisch /lockdown an (muss dann von Hand aufgehoben werden)",
    )
    async def einstellen(
        self, interaction: discord.Interaction,
        aktiv: bool | None = None,
        joins: app_commands.Range[int, 3, 100] | None = None,
        sekunden: app_commands.Range[int, 3, 300] | None = None,
        kontoalter_tage: app_commands.Range[int, 0, 365] | None = None,
        raid_minuten: app_commands.Range[int, 1, 120] | None = None,
        einladungen_pausieren: bool | None = None,
        auto_lockdown: bool | None = None,
    ):
        cfg = self.config(interaction.guild_id)
        for key, value in (("enabled", aktiv), ("joins", joins), ("seconds", sekunden),
                           ("min_age_days", kontoalter_tage), ("raid_minutes", raid_minuten),
                           ("pause_invites", einladungen_pausieren), ("auto_lockdown", auto_lockdown)):
            if value is not None:
                cfg[key] = value
        await self.bot.storage.set(interaction.guild_id, "antiraid", cfg)
        await interaction.response.send_message(embed=self.status_embed(interaction.guild), ephemeral=True)

    @antiraid.command(name="status", description="Anti-Raid- und Lockdown-Status anzeigen.")
    async def status(self, interaction: discord.Interaction):
        await interaction.response.send_message(embed=self.status_embed(interaction.guild), ephemeral=True)

    @antiraid.command(name="raidmodus-beenden", description="Raid-Modus vorzeitig beenden.")
    async def raidmodus_beenden(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not self.raid_active(guild.id):
            return await interaction.response.send_message("Der Raid-Modus ist gerade nicht aktiv.", ephemeral=True)
        self.raid_until.pop(guild.id, None)
        kicked = self.raid_kicks.pop(guild.id, 0)
        text = f"✅ Raid-Modus beendet ({kicked} Joins wurden geblockt)."
        if guild.id in self.raid_paused_invites:
            self.raid_paused_invites.discard(guild.id)
            try:
                await guild.edit(invites_disabled_until=None, reason=f"Raid-Modus beendet von {interaction.user}")
                text += " Einladungen sind wieder aktiv."
            except discord.HTTPException:
                text += " ⚠️ Einladungen konnte ich nicht wieder freigeben – Servereinstellungen → Einladungen."
        await interaction.response.send_message(text, ephemeral=True)

    def status_embed(self, guild: discord.Guild) -> discord.Embed:
        cfg = self.config(guild.id)
        embed = discord.Embed(title="🛡️ Anti-Raid", color=discord.Color.dark_red())
        embed.add_field(name="Status", value="🟢 an" if cfg["enabled"] else "⚫ aus")
        embed.add_field(name="Raid ab", value=f"{cfg['joins']} Joins / {cfg['seconds']}s")
        embed.add_field(name="Mindest-Kontoalter", value=f"{cfg['min_age_days']} Tage" if cfg["min_age_days"] else "aus")
        embed.add_field(name="Raid-Modus-Dauer", value=f"{cfg['raid_minutes']} min")
        embed.add_field(name="Bei Raid Einladungen pausieren", value="🟢 ja" if cfg["pause_invites"] else "⚫ nein")
        embed.add_field(name="Bei Raid Auto-Lockdown", value="🟢 ja" if cfg["auto_lockdown"] else "⚫ nein")
        if self.raid_active(guild.id):
            left = int(self.raid_until[guild.id] - time.monotonic()) // 60 + 1
            embed.add_field(name="Raid-Modus", value=f"🔴 aktiv, noch ~{left} min ({self.raid_kicks[guild.id]} geblockt)")
        embed.add_field(name="Lockdown", value="🔴 aktiv" if self.lockdown_active(guild.id) else "⚫ aus")
        warnings = []
        if not guild.me.guild_permissions.kick_members:
            warnings.append("Mir fehlt 'Mitglieder kicken' – so kann ich niemanden rauswerfen.")
        if (cfg["pause_invites"]) and not guild.me.guild_permissions.manage_guild:
            warnings.append("Für das Pausieren der Einladungen brauche ich 'Server verwalten'.")
        if warnings:
            embed.set_footer(text="⚠️ " + " ".join(warnings))
        return embed

    # ---------- Lockdown ---------- #

    async def start_lockdown(self, guild: discord.Guild, reason: str,
                             actor: discord.abc.User) -> tuple[int, list[str]]:
        everyone, locked, failed = guild.default_role, 0, []
        for channel in [*guild.text_channels, *guild.forums]:
            overwrite = channel.overwrites_for(everyone)
            previous = {perm: _perm_to_str(getattr(overwrite, perm)) for perm in LOCK_PERMS}
            for perm in LOCK_PERMS:
                setattr(overwrite, perm, False)
            try:
                await channel.set_permissions(everyone, overwrite=overwrite, reason=f"Lockdown: {reason}")
            except discord.HTTPException:
                failed.append(channel.mention)
                continue
            # OR IGNORE: Falls schon ein alter Eintrag da ist, bleibt der Original-Zustand erhalten
            await self.bot.db.execute(
                "INSERT OR IGNORE INTO lockdown_channels (guild_id, channel_id, previous) VALUES (?, ?, ?)",
                (guild.id, channel.id, json.dumps(previous)),
            )
            locked += 1

        # Einladungen pausieren – nur wenn sie vorher an waren, damit /lockdown aus nichts falsch "repariert"
        paused = False
        if "INVITES_DISABLED" not in guild.features:
            try:
                await guild.edit(invites_disabled=True, reason=f"Lockdown: {reason}")
                paused = True
            except discord.HTTPException:
                pass

        await self.bot.storage.set(guild.id, "lockdown", {"active": True, "reason": reason, "paused_invites": paused})
        embed = discord.Embed(title="🔒 Lockdown aktiv", color=discord.Color.dark_red(),
                              description=f"{locked} Kanäle gesperrt, neue Joins werden gekickt"
                                          f"{', Einladungen pausiert' if paused else ''}.\n**Grund:** {reason}")
        embed.add_field(name="Ausgelöst von", value=actor.mention)
        await self.bot.modlog(guild, embed)
        return locked, failed

    @lockdown.command(name="an", description="Alle Textkanäle für @everyone sperren und neue Joins blocken.")
    @app_commands.checks.bot_has_permissions(manage_roles=True, manage_channels=True)
    async def lockdown_an(self, interaction: discord.Interaction, grund: str = "Kein Grund angegeben"):
        if self.lockdown_active(interaction.guild_id):
            return await interaction.response.send_message("Der Lockdown läuft schon.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        locked, failed = await self.start_lockdown(interaction.guild, grund, interaction.user)
        text = f"🔒 Lockdown aktiv – {locked} Kanäle gesperrt. Aufheben mit `/lockdown aus`."
        if failed:
            text += f"\n⚠️ Nicht geklappt bei: {', '.join(failed)[:1500]}"
        await interaction.followup.send(text, ephemeral=True)

    @lockdown.command(name="aus", description="Lockdown aufheben und Kanalrechte wiederherstellen.")
    @app_commands.checks.bot_has_permissions(manage_roles=True, manage_channels=True)
    async def lockdown_aus(self, interaction: discord.Interaction):
        guild = interaction.guild
        await interaction.response.defer(ephemeral=True, thinking=True)
        rows = await self.bot.db.fetchall("SELECT channel_id, previous FROM lockdown_channels WHERE guild_id = ?",
                                          (guild.id,))
        restored = 0
        for row in rows:
            channel = guild.get_channel(row["channel_id"])
            if channel is not None:
                overwrite = channel.overwrites_for(guild.default_role)
                for perm, value in json.loads(row["previous"]).items():
                    setattr(overwrite, perm, _str_to_perm(value))
                try:
                    await channel.set_permissions(
                        guild.default_role, overwrite=None if overwrite.is_empty() else overwrite,
                        reason="Lockdown aufgehoben",
                    )
                    restored += 1
                except discord.HTTPException:
                    continue
            await self.bot.db.execute("DELETE FROM lockdown_channels WHERE guild_id = ? AND channel_id = ?",
                                      (guild.id, row["channel_id"]))

        state = self.bot.storage.get(guild.id, "lockdown", {})
        invites_note = ""
        if state.get("paused_invites"):
            try:
                await guild.edit(invites_disabled=False, reason="Lockdown aufgehoben")
                invites_note = " Einladungen sind wieder aktiv."
            except discord.HTTPException:
                invites_note = " ⚠️ Einladungen konnte ich nicht wieder freigeben – Servereinstellungen → Einladungen."

        await self.bot.storage.set(guild.id, "lockdown", None)
        embed = discord.Embed(title="🔓 Lockdown aufgehoben", color=discord.Color.green(),
                              description=f"{restored} Kanäle wiederhergestellt.{invites_note}")
        embed.add_field(name="Aufgehoben von", value=interaction.user.mention)
        await self.bot.modlog(guild, embed)
        await interaction.followup.send(f"🔓 Lockdown aufgehoben – {restored} Kanäle wiederhergestellt.{invites_note}",
                                        ephemeral=True)


class RaidActionButton(discord.ui.DynamicItem[discord.ui.Button], template=r"ar:(?P<action>kick|ban):(?P<event>[0-9]+)"):
    """Button im Raid-Alarm. Persistent über custom_id → klappt auch nach einem Neustart."""

    def __init__(self, event_id: int, action: str):
        label, style, emoji = (("Verdächtige bannen", discord.ButtonStyle.danger, "🔨") if action == "ban"
                               else ("Verdächtige kicken", discord.ButtonStyle.secondary, "👢"))
        super().__init__(discord.ui.Button(label=label, style=style, emoji=emoji, custom_id=f"ar:{action}:{event_id}"))
        self.event_id, self.action = event_id, action

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(int(match["event"]), match["action"])

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("AntiRaid")
        if cog is None or interaction.guild is None:
            return await interaction.response.send_message("⚠️ Anti-Raid ist gerade nicht geladen.", ephemeral=True)
        await cog.handle_raid_action(interaction, self.event_id, self.action)


async def setup(bot: LunasBot) -> None:
    await bot.add_cog(AntiRaid(bot))
