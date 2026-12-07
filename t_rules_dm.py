"""規則提醒私訊：第 1 次與每 10 次、整個伺服器一起算、原子計數。"""
import asyncio
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import rules_dm as r  # noqa: E402

r._DB_PATH = Path(tempfile.mkdtemp()) / "rules.db"

G, G2, U1, U2 = 111, 222, 9001, 9002
ok = []


def ck(n, c, note=""):
    ok.append(bool(c))
    print(f"  {'✅' if c else '❌'} {n} {note}")


def bump_to(target, gid, uid):
    """把某人的計數一路 bump 到 target，中間都不該觸發。"""
    fired = [r.bump(gid, uid)[1] for _ in range(target - r.count_of(gid, uid))]
    return fired


print("  ── 計數與觸發時機 ──")
ck("第 1 次 → 該發", r.bump(G, U1) == (1, True))
ck("第 2 次 → 不發", r.bump(G, U1) == (2, False))
ck("第 3 到 9 次都不發", not any(bump_to(9, G, U1)))
ck("停在第 9 次", r.count_of(G, U1) == 9)
n10, s10 = r.bump(G, U1)
ck("**第 10 次 → 該發**", (n10, s10) == (10, True), f"｜{n10},{s10}")
ck("第 11 到 19 次都不發", not any(bump_to(19, G, U1)))
n20, s20 = r.bump(G, U1)
ck("**第 20 次 → 該發**", (n20, s20) == (20, True), f"｜{n20},{s20}")
ck("第 21 到 29 次都不發", not any(bump_to(29, G, U1)))
n30, s30 = r.bump(G, U1)
ck("**第 30 次 → 該發**", (n30, s30) == (30, True), f"｜{n30},{s30}")

print("  ── 整個伺服器一起算 ──")
ck("**不同伺服器各自從 1 開始**", r.bump(G2, U1) == (1, True))
ck("**不同使用者各自從 1 開始**", r.bump(G, U2) == (1, True))
ck("同一個人的計數不受別人影響", r.count_of(G, U1) == 30)

print("  ── 原子性：同時兩則不能都看到第 1 次 ──")
results = []


def race():
    results.append(r.bump(G2, 7001)[0])


ts = [threading.Thread(target=race) for _ in range(2)]
for t in ts:
    t.start()
for t in ts:
    t.join()
ck("**兩則同時進來 → 得到 1 和 2，不是 1 和 1**",
   sorted(results) == [1, 2], f"｜{sorted(results)}")

print("  ── forget ──")
ck("forget 單一使用者", r.forget(G, user_id=U1) == 1)
ck("forget 後重新從 1 開始", r.bump(G, U1) == (1, True))
ck("forget 整個伺服器", r.forget(G) >= 1)

print("  ── maybe_send 的閘門 ──")


class FakeDM:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send(self, text):
        if self.fail:
            raise _forbidden()
        self.sent.append(text)


class FakeAuthor:
    def __init__(self, uid, bot=False, fail=False):
        self.id = uid
        self.display_name = f"u{uid}"
        self.bot = bot
        self.dm_channel = FakeDM(fail)

    async def create_dm(self):
        return self.dm_channel


class FakeGuild:
    def __init__(self, gid):
        self.id = gid
        self.name = "G"


class FakeChannel:
    def __init__(self, cid):
        self.id = cid
        self.name = "一般"


class FakeMessage:
    def __init__(self, guild, channel, author):
        self.guild = guild
        self.channel = channel
        self.author = author


def _forbidden():
    import discord

    class Resp:
        status = 403
        reason = "Forbidden"
        headers = {}

    try:
        return discord.Forbidden(Resp(), "Cannot send messages to this user")
    except TypeError:
        return discord.HTTPException("Cannot send messages to this user")


def run(m):
    return asyncio.run(r.maybe_send(m))


GG = FakeGuild(G)
ck("私訊（沒有伺服器）不算", not run(FakeMessage(None, FakeChannel(1), FakeAuthor(1))))
ck("機器人的訊息不算", not run(FakeMessage(GG, FakeChannel(2), FakeAuthor(2, bot=True))))

a3 = FakeAuthor(3)
ck("第一次 → 送出", run(FakeMessage(GG, FakeChannel(10), a3)))
ck("**私訊內容就是「注意規則」四個字**",
   a3.dm_channel.sent == ["注意規則"], f"｜{a3.dm_channel.sent}")
ck("第 2 次 → 不送", not run(FakeMessage(GG, FakeChannel(10), a3)))
ck("還是只有一封", len(a3.dm_channel.sent) == 1)

# 補到第 9 次，然後在**另一個頻道**送出第 10 次 —— 證明是伺服器層級計數
bump_to(9, G, 3)
ck("第 9 次時還沒發", len(a3.dm_channel.sent) == 1)
ck("**換頻道也算第 10 次 → 送出第二封**",
   run(FakeMessage(GG, FakeChannel(999), a3)))
ck("現在有兩封", len(a3.dm_channel.sent) == 2)
ck("**內容一模一樣**", a3.dm_channel.sent[1] == "注意規則")

a4 = FakeAuthor(4, fail=True)
ck("對方關私訊 → 回 False 不炸", not run(FakeMessage(GG, FakeChannel(10), a4)))
ck("沒有真的發出去", len(a4.dm_channel.sent) == 0)
ck("失敗也照樣計數", r.count_of(G, 4) == 1)

print("  ── 關掉的話 ──")
r.ENABLED = False
a5 = FakeAuthor(5)
ck("RULES_DM_ENABLED=0 → 完全不動作",
   not run(FakeMessage(GG, FakeChannel(10), a5)))
ck("關掉時連計數都不動", r.count_of(G, 5) == 0)
r.ENABLED = True

print("  ── 只發第 1 次（EVERY=0）──")
r.EVERY = 0
a6 = FakeAuthor(6)
ck("第 1 次 → 送出", run(FakeMessage(GG, FakeChannel(10), a6)))
bump_to(10, G, 6)
ck("**EVERY=0 → 第 10 次不發**", r.count_of(G, 6) == 10)
ck("確認沒有多發", len(a6.dm_channel.sent) == 1)
r.EVERY = 10

print()
print(f"  {'全部通過 ✅' if all(ok) else '有失敗 ❌'}（{sum(ok)}/{len(ok)}）")
sys.exit(0 if all(ok) else 1)
