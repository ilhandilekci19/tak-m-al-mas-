from __future__ import annotations
import os, json, asyncio, random, re, textwrap
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple
from pathlib import Path
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

DATA_DIR = Path("data")
DATA_DIR.mkdir(exist_ok=True)
DEFAULT_BANK = {"questions": [], "next_id": 1}
INTENTS = discord.Intents.default()
INTENTS.message_content = True
load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
if not TOKEN:
    raise RuntimeError(".env içine DISCORD_TOKEN ekleyin veya ortam değişkeni olarak verin.")

class QuizError(Exception):
    pass

def guild_file(guild_id: int) -> Path:
    return DATA_DIR / f"guild_{guild_id}.json"

def load_bank(guild_id: int) -> dict:
    fp = guild_file(guild_id)
    if not fp.exists():
        with fp.open("w", encoding="utf-8") as f:
            json.dump(DEFAULT_BANK, f, ensure_ascii=False, indent=2)
    with fp.open("r", encoding="utf-8") as f:
        return json.load(f)

def save_bank(guild_id: int, bank: dict) -> None:
    fp = guild_file(guild_id)
    with fp.open("w", encoding="utf-8") as f:
        json.dump(bank, f, ensure_ascii=False, indent=2)

def add_question_sa(guild_id: int, q: str, a: str, category: Optional[str]) -> int:
    bank = load_bank(guild_id)
    qid = bank.get("next_id", 1)
    bank["questions"].append({"id": qid, "type": "SA", "q": q.strip(), "a": a.strip(), "category": (category or None)})
    bank["next_id"] = qid + 1
    save_bank(guild_id, bank)
    return qid

def add_question_mc(guild_id: int, q: str, options: List[str], correct_index: int, category: Optional[str]) -> int:
    if not (0 <= correct_index < len(options)):
        raise QuizError("'correct_index' seçenek sınırları dışında.")
    bank = load_bank(guild_id)
    qid = bank.get("next_id", 1)
    bank["questions"].append({"id": qid, "type": "MC", "q": q.strip(), "options": options, "correct": correct_index, "category": (category or None)})
    bank["next_id"] = qid + 1
    save_bank(guild_id, bank)
    return qid

def export_bank(guild_id: int) -> str:
    bank = load_bank(guild_id)
    return json.dumps(bank, ensure_ascii=False, indent=2)

def import_bank(guild_id: int, raw_json: str) -> int:
    data = json.loads(raw_json)
    if not isinstance(data, dict) or "questions" not in data:
        raise QuizError("Geçersiz JSON biçimi: 'questions' anahtarı yok.")
    count = 0
    for q in data["questions"]:
        if not isinstance(q, dict) or "id" not in q or "type" not in q or "q" not in q:
            continue
        count += 1
    save_bank(guild_id, data)
    return count

def list_categories(guild_id: int) -> List[str]:
    bank = load_bank(guild_id)
    cats = sorted({(q.get("category") or "genel").lower() for q in bank["questions"]})
    return cats

def select_questions(guild_id: int, category: Optional[str], mode: str, limit: int) -> List[dict]:
    bank = load_bank(guild_id)
    pool = [q for q in bank["questions"] if (category is None or (q.get("category") or "").lower() == category.lower())]
    if mode.upper() == "MC":
        pool = [q for q in pool if q.get("type") == "MC"]
    elif mode.upper() == "SA":
        pool = [q for q in pool if q.get("type") == "SA"]
    random.shuffle(pool)
    return pool[:limit]

@dataclass
class QuizState:
    channel_id: int
    guild_id: int
    host_id: int
    mode: str
    category: Optional[str]
    time_limit: int
    rounds: int
    questions: List[dict] = field(default_factory=list)
    current_index: int = 0
    scores: Dict[int, int] = field(default_factory=dict)
    running: bool = True
    def current(self) -> Optional[dict]:
        if 0 <= self.current_index < len(self.questions):
            return self.questions[self.current_index]
        return None

ACTIVE: Dict[int, QuizState] = {}

def norm(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"\s+", " ", s)
    tr_map = str.maketrans("çğıöşü", "cgiosu")
    return s.translate(tr_map)

class QuizBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=commands.when_mentioned, intents=INTENTS)
        self.tree = app_commands.CommandTree(self)
    async def setup_hook(self):
        await self.tree.sync()

bot = QuizBot()

class MCView(discord.ui.View):
    def __init__(self, state: QuizState, options: List[str], correct_idx: int):
        super().__init__(timeout=state.time_limit)
        self.state = state
        self.options = options
        self.correct_idx = correct_idx
        letters = ["A", "B", "C", "D", "E", "F"]
        for i, opt in enumerate(options):
            label = f"{letters[i]}. {opt}"
            self.add_item(ChoiceButton(i, label, self))
    async def on_timeout(self):
        ch = bot.get_channel(self.state.channel_id)
        if ch and self.state.running and self.state.current() is not None:
            await ch.send(f"⏰ Süre doldu! Doğru cevap: **{self.options[self.correct_idx]}**")

class ChoiceButton(discord.ui.Button):
    def __init__(self, index: int, label: str, view: MCView):
        super().__init__(style=discord.ButtonStyle.primary, label=label)
        self.index = index
        self.mcview = view
    async def callback(self, interaction: discord.Interaction):
        state = self.mcview.state
        if not state.running:
            return await interaction.response.send_message("Quiz artık aktif değil.", ephemeral=True)
        if self.index == self.mcview.correct_idx:
            uid = interaction.user.id
            state.scores[uid] = state.scores.get(uid, 0) + 1
            await interaction.response.send_message(f"✅ Doğru {interaction.user.mention}! +1 puan", ephemeral=False)
            for child in self.view.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True
            await interaction.message.edit(view=self.view)
        else:
            await interaction.response.send_message("❌ Yanlış", ephemeral=True)

@bot.tree.command(name="quiz_start", description="Quiz başlat (MC veya SA)")
@app_commands.describe(mode="Oyun modu: MC = çoktan seçmeli, SA = kısa cevap", rounds="Tur sayısı", time_limit="Süre sınırı", category="Kategori")
async def quiz_start(inter: discord.Interaction, mode: str="MC", rounds: int=5, time_limit: int=20, category: Optional[str]=None):
    await inter.response.defer(ephemeral=False)
    ch_id = inter.channel_id
    gd = inter.guild
    if gd is None:
        return await inter.followup.send("Bu komut sadece sunucularda çalışır.")
    if ch_id in ACTIVE and ACTIVE[ch_id].running:
        return await inter.followup.send("Bu kanalda zaten aktif bir quiz var.")
    mode = mode.upper()
    if mode not in ("MC","SA"):
        return await inter.followup.send("Geçersiz mode.")
    qs = select_questions(gd.id, category, mode, rounds)
    if len(qs) < rounds:
        return await inter.followup.send("Yeterli sayıda soru yok.")
    state = QuizState(channel_id=ch_id, guild_id=gd.id, host_id=inter.user.id, mode=mode, category=category, time_limit=time_limit, rounds=rounds, questions=qs)
    ACTIVE[ch_id] = state
    await inter.followup.send(f"🎮 Quiz başladı! Mod: {mode} | Kategori: {category or 'hepsi'} | Turlar: {rounds} | Süre: {time_limit}s")
    for i in range(rounds):
        if not state.running: break
        q = state.current()
        if q is None: break
        if mode == "MC":
            options = q["options"]
            correct = q["correct"]
            em = discord.Embed(title=f"Soru {i+1}/{rounds}", description=q["q"], color=0x00AAFF)
            letters = ["A","B","C","D","E","F"]
            desc = []
            for idx, opt in enumerate(options):
                desc.append(f"{letters[idx]}: {opt}")
            em.add_field(name="Seçenekler", value="\n".join(desc), inline=False)
            view = MCView(state, options, correct)
            msg = await inter.channel.send(embed=em, view=view)
            try:
                await asyncio.sleep(state.time_limit)
            except asyncio.CancelledError:
                pass
            for child in view.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True
            try:
                await msg.edit(view=view)
            except Exception:
                pass
        else:
            em = discord.Embed(title=f"Soru {i+1}/{rounds}", description=q["q"], color=0x00AAFF)
            em.set_footer(text=f"{state.time_limit} saniye içinde doğru cevabı yaz!")
            await inter.channel.send(embed=em)
            def check(m: discord.Message):
                return (m.channel.id == state.channel_id and norm(m.content) == norm(q["a"]))
            try:
                msg = await bot.wait_for("message", timeout=state.time_limit, check=check)
            except asyncio.TimeoutError:
                await inter.channel.send(f"⏰ Süre doldu! Doğru cevap: {q['a']}")
            else:
                uid = msg.author.id
                state.scores[uid] = state.scores.get(uid, 0) + 1
                await inter.channel.send(f"✅ Doğru! {msg.author.mention} (+1)")
        state.current_index += 1
        await asyncio.sleep(1)
    state.running = False
    if not state.scores:
        await inter.channel.send("🏁 Quiz bitti. Skor yok.")
    else:
        top = sorted(state.scores.items(), key=lambda kv: kv[1], reverse=True)
        lines = []
        for uid, sc in top:
            user = inter.guild.get_member(uid)
            name = user.display_name if user else str(uid)
            lines.append(f"{name}: {sc}")
        await inter.channel.send("🏁 Quiz bitti! Skorlar:\n" + "\n".join(lines))
    ACTIVE.pop(ch_id, None)

bot.run("")
