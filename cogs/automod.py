"""Automod: Spam, Links, Discord-Einladungen, Caps und Massen-Pings.

Ergänzt Discords eingebaute AutoMod (die macht Wortfilter schon gut) um Dinge, die sie
nicht kann: Spam-Erkennung über Zeit, Link-Whitelist und Eskalation bei Wiederholung.

Ablauf bei einem Verstoß:
1. Nachricht löschen + kurzer Hinweis im Kanal (verschwindet nach ein paar Sekunden)
2. Eintrag im Mod-Log
3. Wer in 10 Minuten X-mal auffällt, bekommt automatisch einen Timeout

Alle Grenzwerte sind pro Server einstellbar (/automod grenzwerte). Ausgenommen sind:
- Leute mit "Nachrichten verwalten" (Mods sollen nicht vom Bot gelöscht werden)
- Kanäle/Kategorien und Rollen aus /automod ausnahme
"""

from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands

from core.bot import LunasBot
from core.cases import create_case, notify_user

RULES = {
    "spam": "Spam (zu viele / gleiche Nachrichten hintereinander)",
    "invites": "Discord-Einladungen zu anderen Servern",
    "links": "Links (außer freigegebene Domains)",
    "caps": "VIEL ZU VIEL CAPSLOCK",
    "mentions": "Massen-Pings (5+ Erwähnungen)",
}
DEFAULT_RULES = {rule: False for rule in RULES}
DEFAULT_DOMAINS = ["tenor.com", "giphy.com", "discord.com", "discordapp.com", "discordapp.net"]

# Standard-Grenzwerte – pro Server änderbar mit /automod grenzwerte
DEFAULT_LIMITS = {
    "spam_messages": 5,       # 5 Nachrichten …
    "spam_seconds": 5,        # … in 5 Sekunden
    "duplicate_count": 3,     # 3x dieselbe Nachricht …
    "duplicate_seconds": 30,  # … in 30 Sekunden
    "caps_percent": 70,       # ab 70 % Großbuchstaben …
    "caps_min_letters": 10,   # … bei mindestens 10 Buchstaben
    "mentions": 5,            # 5+ Erwähnungen in einer Nachricht
    "strikes": 3,             # 3 Verstöße in STRIKE_WINDOW → Timeout (0 = kein Timeout)
    "timeout_minutes": 10,
}
STRIKE_WINDOW = 600  # 10 Minuten

INVITE_RE = re.compile(r"(?:discord(?:app)?\.com/invite|discord\.gg|dsc\.gg)/[\w-]+", re.IGNORECASE)
URL_RE = re.compile(r"https?://([^\s/:?#]+)", re.IGNORECASE)

REASONS = {
    "spam": "Bitte nicht spammen.",
    "invites": "Einladungen zu anderen Servern sind hier nicht erlaubt.",
    "links": "Links sind hier nur von freigegebenen Seiten erlaubt.",
    "caps": "Bitte nicht so viel Caps.",
    "mentions": "Bitte nicht so viele Leute auf einmal pingen.",
}


# ---------- reine Prüf-Funktionen (ohne Discord, leicht zu testen) ---------- #


def has_invite(text: str) -> bool:
    return bool(INVITE_RE.search(text))


def forbidden_links(text: str, allowed: list[str]) -> list[str]:
    bad = []
    for domain in URL_RE.findall(text):
        domain = domain.lower().removeprefix("www.")
        if not any(domain == a or domain.endswith("." + a) for a in allowed):
            bad.append(domain)
    return bad


def too_much_caps(text: str, percent: int = DEFAULT_LIMITS["caps_percent"],
                  min_letters: int = DEFAULT_LIMITS["caps_min_letters"]) -> bool:
    letters = [c for c in text if c.isalpha()]
    if len(letters) < min_letters:
        return False
    return sum(c.isupper() for c in letters) / len(letters) * 100 >= percent


@dataclass
class SpamTracker:
    times: deque[float]
    recent: deque[tuple[float, str]]
    spam_seconds: float
    duplicate_seconds: float

    @classmethod
    def new(cls, limits: dict | None = None) -> SpamTracker:
        limits = {**DEFAULT_LIMITS, **(limits or {})}
        return cls(deque(maxlen=limits["spam_messages"]), deque(maxlen=limits["duplicate_count"]),
                   limits["spam_seconds"], limits["duplicate_seconds"])

    def hit(self, content: str, now: float) -> bool:
        """Speichert die Nachricht und sagt, ob das jetzt Spam ist."""
        self.times.append(now)
        self.recent.append((now, content.strip().lower()))
        too_fast = len(self.times) == self.times.maxlen and now - self.times[0] <= self.spam_seconds
        same = (
            len(self.recent) == self.recent.maxlen
            and bool(content.strip())
            and len({c for _, c in self.recent}) == 1
            and now - self.recent[0][0] <= self.duplicate_seconds
        )
        return too_fast or same


def is_exempt_channel(channel: discord.abc.GuildChannel | discord.Thread, exempt_ids: list[int]) -> bool:
    """Kanal selbst, sein Elternkanal (bei Threads) oder seine Kategorie steht auf der Ausnahmeliste."""
    ids = {channel.id}
    parent = getattr(channel, "parent", None)
    if parent is not None:
        ids.add(parent.id)
        if parent.category_id:
            ids.add(parent.category_id)
    if getattr(channel, "category_id", None):
        ids.add(channel.category_id)
    return bool(ids & set(exempt_ids))


# ---------- Cog ---------- #


@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
class Automod(commands.GroupCog, group_name="automod", group_description="Automatische Moderation einstellen"):
    def __init__(self, bot: LunasBot):
        self.bot = bot
        self.spam: dict[tuple[int, int], SpamTracker] = {}
        self.strikes: dict[tuple[int, int], deque[float]] = defaultdict(deque)
        self.last_notice: dict[tuple[int, int], float] = {}

    def limits(self, guild_id: int) -> dict[str, int]:
        return {**DEFAULT_LIMITS, **self.bot.storage.get(guild_id, "automod_limits", {})}

    def exemptions(self, guild_id: int) -> dict[str, list[int]]:
        return {"channels": [], "roles": [], **self.bot.storage.get(guild_id, "automod_exempt", {})}

    def rules(self, guild_id: int) -> dict[str, bool]:
        return {**DEFAULT_RULES, **self.bot.storage.get(guild_id, "automod", {})}

    def domains(self, guild_id: int) -> list[str]:
        return self.bot.storage.get(guild_id, "automod_domains", DEFAULT_DOMAINS)

    # ---------- Prüfen ---------- #

    def check(self, message: discord.Message) -> str | None:
        """Gibt die verletzte Regel zurück oder None."""
        rules = self.rules(message.guild.id)
        limits = self.limits(message.guild.id)
        text = message.content
        key = (message.guild.id, message.author.id)

        # Spam zuerst tracken, auch wenn die Nachricht gleich wegen was anderem fliegt
        if rules["spam"]:
            tracker = self.spam.get(key) or self.spam.setdefault(key, SpamTracker.new(limits))
            if tracker.hit(text, time.monotonic()):
                return "spam"
        if rules["invites"] and has_invite(text):
            return "invites"
        if rules["links"] and forbidden_links(text, self.domains(message.guild.id)):
            return "links"
        if rules["mentions"] and (
            message.mention_everyone
            or len(set(message.raw_mentions) | set(message.raw_role_mentions)) >= limits["mentions"]
        ):
            return "mentions"
        if rules["caps"] and too_much_caps(text, limits["caps_percent"], limits["caps_min_letters"]):
            return "caps"
        return None

    def exempt(self, message: discord.Message) -> bool:
        if message.guild is None or message.author.bot or not isinstance(message.author, discord.Member):
            return True
        perms = message.channel.permissions_for(message.author)
        if perms.manage_messages or perms.administrator:
            return True
        exempt = self.exemptions(message.guild.id)
        if is_exempt_channel(message.channel, exempt["channels"]):
            return True
        return any(role.id in exempt["roles"] for role in message.author.roles)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if self.exempt(message):
            return
        if rule := self.check(message):
            await self.punish(message, rule)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        # Sonst schreibt man was Harmloses und editiert den Invite-Link nachträglich rein
        if before.content == after.content or self.exempt(after):
            return
        rules = self.rules(after.guild.id)
        text = after.content
        rule = (
            "invites" if rules["invites"] and has_invite(text)
            else "links" if rules["links"] and forbidden_links(text, self.domains(after.guild.id))
            else None
        )
        if rule:
            await self.punish(after, rule)

    async def punish(self, message: discord.Message, rule: str) -> None:
        guild, member = message.guild, message.author
        key = (guild.id, member.id)
        now = time.monotonic()

        self.bot.suppressed_deletes.add(message.id)
        try:
            await message.delete()
        except discord.NotFound:
            pass
        except discord.Forbidden:
            self.bot.suppressed_deletes.discard(message.id)
            return  # Bot darf hier nicht löschen → nichts tun statt halb zu reagieren

        # Hinweis max. alle 10 Sekunden pro User, sonst spammt der Bot beim Spam mit
        if now - self.last_notice.get(key, 0) > 10:
            self.last_notice[key] = now
            try:
                await message.channel.send(f"🛡️ {member.mention} {REASONS[rule]}", delete_after=6,
                                           allowed_mentions=discord.AllowedMentions(users=True))
            except discord.HTTPException:
                pass

        reason = f"Automod: {RULES[rule]}"
        if message.content:
            reason += f"\n> {message.content[:300]}"
        await create_case(self.bot, guild, member, guild.me, "automod", reason)

        limits = self.limits(guild.id)
        if not limits["strikes"]:
            return
        strikes = self.strikes[key]
        strikes.append(now)
        while strikes and now - strikes[0] > STRIKE_WINDOW:
            strikes.popleft()
        if len(strikes) >= limits["strikes"]:
            strikes.clear()
            timeout_reason = f"Automod: {limits['strikes']} Verstöße in {STRIKE_WINDOW // 60} Minuten"
            duration = timedelta(minutes=limits["timeout_minutes"])
            try:
                await member.timeout(duration, reason=timeout_reason)
            except discord.HTTPException:
                return
            seconds = int(duration.total_seconds())
            await notify_user(member, guild, "timeout", timeout_reason, seconds)
            await create_case(self.bot, guild, member, guild.me, "timeout", timeout_reason, seconds)

    # ---------- Einstellungen ---------- #

    @app_commands.command(name="regel", description="Automod-Regel an- oder ausschalten.")
    @app_commands.choices(regel=[app_commands.Choice(name=desc, value=key) for key, desc in RULES.items()]
                          + [app_commands.Choice(name="Alle Regeln", value="alle")])
    async def regel(self, interaction: discord.Interaction, regel: str, aktiv: bool):
        rules = self.rules(interaction.guild_id)
        for key in (RULES if regel == "alle" else [regel]):
            rules[key] = aktiv
        await self.bot.storage.set(interaction.guild_id, "automod", rules)
        name = "Alle Regeln" if regel == "alle" else RULES[regel]
        await interaction.response.send_message(f"✅ {name}: **{'an' if aktiv else 'aus'}**", ephemeral=True)

    @app_commands.command(name="domain", description="Domain für Links freigeben oder sperren.")
    @app_commands.describe(domain="z.B. youtube.com (Subdomains zählen mit)")
    async def domain(self, interaction: discord.Interaction, domain: str, erlauben: bool):
        domain = domain.lower().strip().removeprefix("https://").removeprefix("http://").removeprefix("www.").strip("/")
        domains = list(self.domains(interaction.guild_id))
        if erlauben and domain not in domains:
            domains.append(domain)
        elif not erlauben and domain in domains:
            domains.remove(domain)
        await self.bot.storage.set(interaction.guild_id, "automod_domains", domains)
        await interaction.response.send_message(
            f"✅ `{domain}` ist jetzt {'erlaubt' if erlauben else 'gesperrt'}.", ephemeral=True
        )

    @app_commands.command(name="grenzwerte", description="Ab wann Automod eingreift (nur was du angibst, wird geändert).")
    @app_commands.describe(
        spam_nachrichten="So viele Nachrichten …",
        spam_sekunden="… in so vielen Sekunden = Spam",
        gleiche_nachrichten="So oft dieselbe Nachricht (in 30 s) = Spam",
        caps_prozent="Ab so viel % Großbuchstaben (Nachrichten ab 10 Buchstaben)",
        pings="Ab so vielen Erwähnungen in einer Nachricht",
        verstoesse="Nach so vielen Verstößen in 10 min gibt's Timeout (0 = nie)",
        timeout_minuten="So lange dauert dieser Timeout",
    )
    async def grenzwerte(
        self, interaction: discord.Interaction,
        spam_nachrichten: app_commands.Range[int, 3, 30] | None = None,
        spam_sekunden: app_commands.Range[int, 2, 60] | None = None,
        gleiche_nachrichten: app_commands.Range[int, 2, 10] | None = None,
        caps_prozent: app_commands.Range[int, 50, 100] | None = None,
        pings: app_commands.Range[int, 2, 50] | None = None,
        verstoesse: app_commands.Range[int, 0, 20] | None = None,
        timeout_minuten: app_commands.Range[int, 1, 10080] | None = None,
    ):
        limits = self.limits(interaction.guild_id)
        for key, value in (("spam_messages", spam_nachrichten), ("spam_seconds", spam_sekunden),
                           ("duplicate_count", gleiche_nachrichten), ("caps_percent", caps_prozent),
                           ("mentions", pings), ("strikes", verstoesse), ("timeout_minutes", timeout_minuten)):
            if value is not None:
                limits[key] = value
        await self.bot.storage.set(interaction.guild_id, "automod_limits", limits)
        # Spam-Zähler dieses Servers neu anlegen, damit die neuen Grenzen sofort gelten
        for key in [k for k in self.spam if k[0] == interaction.guild_id]:
            del self.spam[key]
        await interaction.response.send_message(embed=self.settings_embed(interaction.guild), ephemeral=True)

    @app_commands.command(name="ausnahme", description="Kanal/Kategorie oder Rolle vom Automod ausnehmen (oder wieder aufnehmen).")
    @app_commands.describe(kanal="Kanal oder ganze Kategorie", rolle="Rolle, deren Mitglieder ignoriert werden",
                           ausnehmen="an = ausnehmen, aus = Automod gilt wieder")
    async def ausnahme(self, interaction: discord.Interaction, ausnehmen: bool,
                       kanal: discord.TextChannel | discord.CategoryChannel | discord.VoiceChannel
                       | discord.ForumChannel | None = None,
                       rolle: discord.Role | None = None):
        if kanal is None and rolle is None:
            return await interaction.response.send_message("Gib einen Kanal und/oder eine Rolle an.", ephemeral=True)
        exempt = self.exemptions(interaction.guild_id)
        for bucket, obj in (("channels", kanal), ("roles", rolle)):
            if obj is None:
                continue
            ids = set(exempt[bucket])
            ids.add(obj.id) if ausnehmen else ids.discard(obj.id)
            exempt[bucket] = sorted(ids)
        await self.bot.storage.set(interaction.guild_id, "automod_exempt", exempt)
        await interaction.response.send_message(embed=self.settings_embed(interaction.guild), ephemeral=True)

    def settings_embed(self, guild: discord.Guild) -> discord.Embed:
        rules, limits, exempt = self.rules(guild.id), self.limits(guild.id), self.exemptions(guild.id)
        embed = discord.Embed(title="🛡️ Automod", color=discord.Color.dark_gold())
        embed.description = "\n".join(f"{'🟢' if rules[k] else '⚫'} {desc}" for k, desc in RULES.items())
        embed.add_field(name="Grenzwerte", inline=False, value=(
            f"Spam: {limits['spam_messages']} Nachrichten / {limits['spam_seconds']}s · "
            f"{limits['duplicate_count']}x dieselbe Nachricht\n"
            f"Caps: ab {limits['caps_percent']} % · Pings: ab {limits['mentions']}\n"
            + (f"Timeout: {limits['timeout_minutes']} min nach {limits['strikes']} Verstößen in 10 min"
               if limits["strikes"] else "Kein automatischer Timeout")
        ))
        embed.add_field(name="Erlaubte Domains", value=", ".join(f"`{d}`" for d in self.domains(guild.id))[:1024]
                        or "—", inline=False)
        embed.add_field(name="Ausgenommene Kanäle", value=" ".join(f"<#{c}>" for c in exempt["channels"])[:1024] or "—")
        embed.add_field(name="Ausgenommene Rollen", value=" ".join(f"<@&{r}>" for r in exempt["roles"])[:1024] or "—")
        return embed

    @app_commands.command(name="anzeigen", description="Aktuelle Automod-Einstellungen.")
    async def anzeigen(self, interaction: discord.Interaction):
        embed = self.settings_embed(interaction.guild)
        embed.set_footer(text="Mods mit 'Nachrichten verwalten' sind ausgenommen. "
                              "Wortfilter: Servereinstellungen → AutoMod (Discord-eigen).")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: LunasBot) -> None:
    await bot.add_cog(Automod(bot))
