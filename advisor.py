import argparse
from collections import deque
import json
import os
from pathlib import Path
import time
import tkinter as tk

from advisor_policy import UPGRADE_RESERVE, Decision, advise, match_budget
from advisor_reference import TRICK_NAMES, drink_reward_id
from install_bridge import READER_VERSION, data_directory, installed_bridge_version, run_setup, setup_bridge


CUP_HEADERS = ("杯位", "酒强", "建议选择率", "预计赢", "预计输", "预计平", "继续率")
COIN_CAP = 999
MAX_STATE_SIZE = 16_384
CUP_STAGES = frozenset(("offer", "cards", "trick", "card_result", "pick"))
HISTORY_STAGES = CUP_STAGES | {"settling", "rule", "discard", "trick_overuse", "between_matches", "reader_error"}


def percent(value):
    digits = 0 if value * 100 == int(value * 100) else 1
    return f"{float(value):.{digits}%}"


def percent_range(bounds):
    lower, upper = bounds
    left = percent(lower)
    return left if lower == upper else f"{left[:-1]}–{percent(upper)}"


def cup_values(row):
    strength = "/".join(map(str, row.strengths))
    if row.strength_source:
        strength = f"{strength} · {row.strength_source}" if strength else row.strength_source
    return row.name, strength, percent(row.selection), *(percent_range(bounds) for bounds in row.bounds)


def rule_amounts(rule):
    amounts = f"当前金币 {rule.coins:,}    ·    刷新消耗 {rule.refresh_cost:,}"
    if rule.can_refresh:
        amounts += f"    ·    刷新后剩余 {rule.coins - rule.refresh_cost:,}"
    return amounts


def discard_amounts(discard):
    amounts = f"需弃 {discard.required} 张"
    if discard.selected is not None:
        amounts += f"    ·    已选 {discard.selected} 张"
    if type(discard.hand_limit) is int:
        amounts += f"    ·    手牌上限 {discard.hand_limit} 张"
    return amounts


def coin_limit(wallet):
    cap = wallet.get("coin_cap")
    return cap if type(cap) is int and cap > 0 else COIN_CAP


def status_text(state):
    wallet = state.get("wallet") or {}
    limit, coins = state.get("hand_limit"), wallet.get("coins")
    hand = state.get("hand")
    hand_count = state.get("hand_count", len(hand) if isinstance(hand, list) else None)
    text = "游戏接口已连接"
    if type(limit) is int and type(hand_count) is int:
        text += f"    ·    手牌 {hand_count}/{limit}"
    if type(coins) is int:
        text += f"    ·    金币 {coins:,}/{coin_limit(wallet):,}"
    last = wallet.get("last_discard")
    if isinstance(last, dict) and type(last.get("coins")) is int:
        text += f"    ·    上次弃牌 +{last['coins']:,}"
    if state.get("doping_active") is True:
        text += "\n兴奋剂生效，每喝一杯触发恶魔之肝"
    if type(coins) is int:
        text += f"\n升级预留目标 {UPGRADE_RESERVE:,}    ·    对局可花 {match_budget(coins):,}"
        if coins < UPGRADE_RESERVE:
            text += f"    ·    离目标还差 {UPGRADE_RESERVE - coins:,}"
    return text


def discard_reward(state, count):
    wallet = state.get("wallet") or {}
    per_card = wallet.get("discard_per_card")
    if type(per_card) is not int:
        return "等待读取弃牌奖励"
    gross = count * per_card
    text = f"基础奖励 {per_card:,} 金币/张 × {count} 张 = {gross:,} 金币"
    coins, gain = wallet.get("coins"), wallet.get("gain_multiplier")
    cap = coin_limit(wallet)
    adjusted = wallet.get("discard_reward_adjusted") if wallet.get("discard_reward_count") == count else None
    if type(adjusted) is not int and gain == 1:
        adjusted = gross
    if type(coins) is int and (type(adjusted) is int or coins >= cap):
        credited = min(max(0, cap - coins), max(0, adjusted or 0))
        text += f"\n预计到账 +{credited:,}，余额 {min(coins + credited, cap):,}/{cap:,}"
        if coins + credited >= cap:
            text += "（达到金币上限）"
    elif isinstance(gain, (int, float)):
        text += f"\n当前金币获得倍率 ×{gain:g}，以实际到账为准。"
    return text


def public_drink_text(state):
    drinks = []
    for drink in state.get("public_drinks") or ():
        name = drink.get("name") or "未知酒"
        abv = drink.get("abv")
        prize = TRICK_NAMES.get(drink_reward_id(drink))
        details = f"{name} {abv:+d}" if type(abv) is int else f"{name}（动态酒强）"
        if type(abv) is int and drink.get("dynamic") is True:
            details += "（动态）"
        if prize:
            details += f" → {prize}"
        drinks.append(details)
    return "起始公开酒组  " + "、".join(drinks) if drinks else ""


def cup_reward_text(cups):
    entries = []
    for cup in cups:
        if cup.rewards:
            outcomes = "、".join(f"{percent(chance)} {card}" for _, card, chance in cup.rewards)
            entries.append(f"{cup.name} {outcomes}")
    return "喝到后的掉牌    " + "    ·    ".join(entries) if entries else ""


class StateReader:
    def __init__(self, path, max_age=5):
        self.path = path
        self.max_age = max_age
        self.signature = None
        self.raw = None
        self.state = None

    @staticmethod
    def file_signature(info):
        return info.st_mtime_ns, info.st_ino, info.st_size

    def read(self):
        now = time.time()
        try:
            info = self.path.stat()
            if now - info.st_mtime > self.max_age or info.st_size > MAX_STATE_SIZE:
                return None
            if self.file_signature(info) == self.signature:
                return self.state
            with self.path.open("rb") as stream:
                info = os.fstat(stream.fileno())
                raw = stream.read(MAX_STATE_SIZE + 1)
            if now - info.st_mtime > self.max_age or len(raw) > MAX_STATE_SIZE:
                return None
        except OSError:
            return None

        self.signature = self.file_signature(info)
        if raw != self.raw:
            self.raw = raw
            try:
                state = json.loads(raw)
            except ValueError:
                state = None
            self.state = (state if isinstance(state, dict) and state.get("schema") == 1
                          and state.get("perspective") == "player" else None)
        return self.state


def read_state(path, max_age=5):
    return StateReader(path, max_age).read()


class RoundHistory:
    def __init__(self, path, max_bytes=256 * 1024):
        self.path = path
        self.max_bytes = max_bytes
        self.pending = deque(maxlen=60)

    def record(self, state, decision):
        if state.get("stage") not in HISTORY_STAGES:
            return
        self.pending.append({
            "time": time.time(),
            "state": state,
            "advice": decision.action,
            "reason": decision.explanation,
            "cups": [cup_values(cup) for cup in decision.cups],
        })

    def flush(self):
        if not self.pending:
            return
        lines = []
        remaining = self.max_bytes
        for entry in reversed(self.pending):
            line = (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            if len(line) > remaining:
                break
            lines.append(line)
            remaining -= len(line)
        if not lines:
            self.pending.clear()
            return
        payload = b"".join(reversed(lines))
        try:
            if self.path.exists() and self.path.stat().st_size + len(payload) > self.max_bytes:
                self.path.replace(self.path.with_suffix(".previous.jsonl"))
            with self.path.open("ab") as stream:
                stream.write(payload)
        except OSError:
            return
        self.pending.clear()


def claim_window(path):
    import msvcrt

    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name("advisor-window.lock").open("a+b")
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        lock.close()
        return None
    return lock


def show_advisor(state_path, history=None):
    root = tk.Tk()
    root.title("杯策 · CupTactics")
    icon = Path(__file__).resolve().parent / "assets" / "cup-tactics.ico"
    if os.name == "nt" and icon.is_file():
        root.iconbitmap(default=str(icon))
    root.configure(bg="#211c23")
    root.geometry("640x620")
    root.minsize(565, 490)
    reader = StateReader(state_path)
    shown = None
    shown_hints = None
    rendered_state = object()
    last_read_time = -1.0

    status = tk.Label(root, anchor="w", justify="left", bg="#211c23", fg="#d3b996",
                      font=("Microsoft YaHei UI", 10))
    status.pack(fill="x", padx=24, pady=(17, 8))
    action = tk.Label(root, anchor="w", justify="left", bg="#211c23", fg="#fff6eb", wraplength=588,
                      font=("Microsoft YaHei UI", 21, "bold"))
    action.pack(fill="x", padx=24)
    reason = tk.Label(root, anchor="nw", justify="left", bg="#211c23", fg="#e0d4dc",
                      font=("Microsoft YaHei UI", 10), wraplength=588)
    reason.pack(fill="x", padx=24, pady=(4, 12))
    setup_button = tk.Button(root, command=lambda: install_game_bridge(), bg="#64374f",
                             activebackground="#804964", fg="#fff6eb", activeforeground="#fff6eb",
                             font=("Microsoft YaHei UI", 10, "bold"), relief="flat", padx=12, pady=5)
    drink_summary = tk.Label(root, anchor="nw", justify="left", bg="#211c23", fg="#d3b996",
                             font=("Microsoft YaHei UI", 9), wraplength=588)

    card_panel = tk.Frame(root, bg="#302831")
    card_panel.pack(fill="x", padx=24, pady=(0, 12))
    card_status = tk.Label(card_panel, anchor="w", bg="#302831", fg="#fff6eb",
                           font=("Microsoft YaHei UI", 11, "bold"))
    card_status.pack(fill="x", padx=12, pady=(7, 0))
    card_reason = tk.Label(card_panel, anchor="w", justify="left", bg="#302831", fg="#dcced8",
                           font=("Microsoft YaHei UI", 9), wraplength=560)
    card_reason.pack(fill="x", padx=12, pady=(1, 7))
    wallet = tk.Label(card_panel, anchor="w", justify="left", bg="#302831", fg="#ffdaa2",
                      font=("Microsoft YaHei UI", 10, "bold"), wraplength=560)

    table_title = tk.Label(root, text="现在直接选杯", anchor="w", bg="#211c23", fg="#d3b996",
                           font=("Microsoft YaHei UI", 10, "bold"))
    table_title.pack(fill="x", padx=24, pady=(0, 4))
    table = tk.Frame(root, bg="#211c23")
    table.pack(fill="x", padx=24)

    for column, (title, minimum) in enumerate(zip(CUP_HEADERS, (84, 77, 85, 65, 65, 65, 65), strict=True)):
        table.columnconfigure(column, weight=1, minsize=minimum)
        header = tk.Label(table, text=title, bg="#211c23", fg="#bdabba", anchor="center",
                          font=("Microsoft YaHei UI", 9), pady=3)
        header.grid(row=0, column=column, sticky="nsew")

    cells = []
    for index in range(3):
        row = []
        for column in range(len(CUP_HEADERS)):
            cell = tk.Label(table, anchor="center", fg="#fff6eb", width=1,
                            font=("Microsoft YaHei UI", 10), pady=5)
            cell.grid(row=index + 1, column=column, sticky="nsew", pady=(1, 0))
            row.append(cell)
        cells.append(row)

    notes = tk.Label(root, anchor="w", justify="left", bg="#211c23", fg="#bdabba",
                     font=("Microsoft YaHei UI", 9), wraplength=588)
    notes.pack(fill="x", padx=24, pady=(7, 12))

    def show_table(visible):
        if visible and not table.winfo_manager():
            placement = {"before": hand_panel} if hand_panel.winfo_manager() else {}
            table_title.pack(fill="x", padx=24, pady=(0, 4), **placement)
            table.pack(fill="x", padx=24, **placement)
            notes.pack(fill="x", padx=24, pady=(7, 12), **placement)
        elif not visible:
            for widget in (table_title, table, notes):
                widget.pack_forget()

    hand_panel = tk.Frame(root, bg="#302831")
    hand_details = tk.Text(hand_panel, height=5, width=1, wrap="word", padx=10, pady=7,
                           bd=0, bg="#302831", fg="#dcced8", font=("Microsoft YaHei UI", 9))
    hand_details.tag_configure("card", foreground="#fff6eb")
    scroll = tk.Scrollbar(hand_panel, command=hand_details.yview)
    scroll.pack(side="right", fill="y")
    hand_details.configure(yscrollcommand=scroll.set, state="disabled")
    hand_details.pack(side="left", fill="both", expand=True)

    def show_hand(hints):
        nonlocal shown_hints
        if shown_hints == hints:
            return
        shown_hints = hints
        if hints:
            if not hand_panel.winfo_manager():
                hand_panel.pack(fill="both", expand=True, padx=24, pady=(0, 12))
            hand_details.configure(state="normal")
            hand_details.delete("1.0", "end")
            for hint in hints:
                hand_details.insert("end", hint.label, "card")
                hand_details.insert("end", "  " + hint.reason + "\n")
            hand_details.configure(state="disabled")
        else:
            hand_panel.pack_forget()

    def fit_text(event):
        if event.widget is root:
            action.configure(wraplength=event.width - 48)
            reason.configure(wraplength=event.width - 48)
            drink_summary.configure(wraplength=event.width - 48)
            card_reason.configure(wraplength=event.width - 72)
            wallet.configure(wraplength=event.width - 72)
            notes.configure(wraplength=event.width - 48)

    root.bind("<Configure>", fit_text)

    def render(decision, reward="", public_drinks="", settlement_note=""):
        nonlocal shown
        if shown == (decision, reward, public_drinks, settlement_note):
            return
        previous = shown[0] if shown else None
        shown = decision, reward, public_drinks, settlement_note
        action.configure(text=decision.action)
        reason.configure(text=decision.explanation)
        if public_drinks:
            drink_summary.configure(text=public_drinks)
            drink_summary.pack(fill="x", padx=24, pady=(0, 10), after=reason)
        else:
            drink_summary.pack_forget()
        show_table(bool(decision.cups))
        if decision.rule or decision.discard or decision.card:
            card_panel.pack(fill="x", padx=24, pady=(0, 12), after=drink_summary if public_drinks else reason)
        else:
            card_panel.pack_forget()
        if decision.rule is not None:
            card_status.configure(text=f"规则   {decision.rule.name}")
            card_reason.configure(text=decision.rule.effect)
            wallet.configure(text=rule_amounts(decision.rule))
            wallet.pack(fill="x", padx=12, pady=(3, 12))
            show_hand(())
        elif decision.discard is not None:
            card_status.configure(text="弃牌建议")
            card_reason.configure(text=reward)
            wallet.configure(text=discard_amounts(decision.discard))
            wallet.pack(fill="x", padx=12, pady=(3, 12))
            show_hand(decision.discard.picks)
        else:
            wallet.pack_forget()
            card_status.configure(text=f"用牌   {decision.card}" if decision.card else "")
            card_reason.configure(text=decision.card_explanation)
            show_hand(decision.hints)
        if not decision.cups:
            return
        title = "现在直接选杯"
        if decision.action.startswith("打碎"):
            title = "打碎不同杯时的结果"
        elif decision.action in ("酒诡结果已更新", "酒诡演出中", "出牌对话中"):
            title = "开放选杯后的预测"
        table_title.configure(text=title)
        notes.configure(text=settlement_note)
        if previous and previous.cups == decision.cups:
            return
        for index, row in enumerate(cells):
            cup = decision.cups[index]
            preferred = cup.preferred
            values = cup_values(cup)
            background = "#513345" if preferred else "#2a242c" if index % 2 == 0 else "#302831"
            for column, (cell, value) in enumerate(zip(row, values, strict=True)):
                if preferred and column == 0:
                    value = f"{value} · 推荐"
                cell.configure(text=value, bg=background, fg="#f8d6e5" if preferred else "#fff6eb",
                               font=("Microsoft YaHei UI", 10, "bold" if preferred else "normal"))

    def show_connection():
        try:
            version = installed_bridge_version(state_path.parent)
        except OSError:
            version = None
        if version is not None and version < READER_VERSION:
            show_bridge_upgrade(False)
            return
        if version is not None:
            status.configure(text="游戏接口已安装")
            decision = Decision("等待游戏数据", "请从 Steam 启动游戏并进入酒桌。已在酒桌时，可退出游戏并修复接口。",
                                "等待对局", "")
            setup_button.configure(text="修复游戏接口")
        else:
            status.configure(text="游戏接口未就绪")
            decision = Decision("安装游戏接口", "游戏退出后，点击下方按钮安装，再从 Steam 启动游戏并进入酒桌。",
                                "等待对局", "")
            setup_button.configure(text="安装游戏接口")
        render(decision)
        setup_button.pack(anchor="w", padx=24, pady=(0, 12), after=reason)

    def show_bridge_upgrade(game_active):
        status.configure(text="检测到旧版游戏接口")
        setup_button.configure(text="更新游戏接口")
        instruction = "请先退出游戏，再点击下方按钮。更新完成后从 Steam 启动游戏。" if game_active else (
            "请点击下方按钮，更新完成后从 Steam 启动游戏。")
        render(Decision("更新游戏接口", instruction, "", ""))
        setup_button.pack(anchor="w", padx=24, pady=(0, 12), after=reason)

    def install_game_bridge():
        setup_bridge(root, state_dir=state_path.parent)
        if rendered_state is None:
            show_connection()

    def refresh():
        nonlocal rendered_state, last_read_time
        root.after(50, refresh)
        now = time.monotonic()
        state = reader.read()
        if state is not None:
            last_read_time = now
        elif now - last_read_time < 0.3:
            return
        if state is rendered_state:
            return
        rendered_state = state
        if state is None:
            show_connection()
        elif not isinstance(state.get("reader_version"), int) or state["reader_version"] < READER_VERSION:
            show_bridge_upgrade(True)
        else:
            setup_button.pack_forget()
            status.configure(text=status_text(state))
            decision = advise(state)
            reward = discard_reward(state, decision.discard.required) if decision.discard else ""
            drinks = public_drink_text(state) if state.get("stage") in CUP_STAGES else ""
            notes_text = "表格是本轮预测，区间覆盖梵每种可能的选杯。"
            offsets = [effect["value"] for effect in state.get("player_drink_effects") or ()
                       if effect.get("kind") == "add"]
            if offsets:
                notes_text += f"已计入你的每杯醉意修正 {sum(offsets):+d}。"
            if any(effect.get("kind") == "redirect" for effect in state.get("player_drink_effects") or ()):
                notes_text += "呕吐之吻把你本回合增加的醉意转给梵。"
            if state.get("femme_overkill_margin"):
                notes_text += "终杯宣告下，只把超醉计为击败梵。"
            if state.get("player_blessing_drop"):
                notes_text += "梵的祝福下，喝得不比梵烈会扣醉意上限。"
            drops = cup_reward_text(decision.cups)
            if drops:
                notes_text += "\n" + drops
            render(decision, reward, drinks, notes_text)
            if history is not None:
                history.record(state, decision)

    def flush_history():
        history.flush()
        root.after(1000, flush_history)

    refresh()
    if history is not None:
        root.after(1000, flush_history)
    try:
        root.mainloop()
    finally:
        if history is not None:
            history.flush()


def main():
    parser = argparse.ArgumentParser(description="杯策 · CupTactics")
    parser.add_argument("--state", type=Path, default=data_directory() / "state-v11.json")
    parser.add_argument("--once", action="store_true", help="读取一帧并在终端打印建议")
    parser.add_argument("--install-bridge", nargs="?", const="", metavar="GAME_DIR", help="安装只读游戏桥接")
    args = parser.parse_args()
    if args.install_bridge is not None:
        run_setup(args.install_bridge)
        return
    if args.once:
        state = read_state(args.state)
        if state is None:
            parser.exit(1, "没有最新的对局状态。\n")
        decision = advise(state)
        print(decision.action, decision.explanation, sep="\n")
        if state.get("wallet"):
            print(status_text(state))
        if state.get("stage") in CUP_STAGES and state.get("public_drinks"):
            print(public_drink_text(state))
        if decision.rule:
            rule = decision.rule
            print(rule.name, rule.effect, rule_amounts(rule), sep="\n")
            return
        hints = decision.hints
        if decision.discard:
            print(discard_amounts(decision.discard))
            print(discard_reward(state, decision.discard.required))
            hints = decision.discard.picks
        elif decision.card:
            print(f"用牌  {decision.card}", decision.card_explanation, sep="\n")
        for hint in hints:
            print(hint.label, hint.reason)
        if decision.cups:
            print(*CUP_HEADERS, sep="\t")
            for row in decision.cups:
                print(*cup_values(row), sep="\t")
            drops = cup_reward_text(decision.cups)
            if drops:
                print(drops)
        return
    lock = claim_window(args.state)
    if lock is not None:
        with lock:
            show_advisor(args.state, RoundHistory(args.state.with_name("round-history.jsonl")))


if __name__ == "__main__":
    main()
