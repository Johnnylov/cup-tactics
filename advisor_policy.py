from collections import Counter
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import lru_cache
from itertools import combinations, combinations_with_replacement, permutations
import re

from advisor_reference import BAD_BUZZ, LIVERS, TRICK_NAMES, card_value, drink_reward_id, find_rule


CUP_LABELS = ("左杯", "中杯", "右杯")
CUP_PREFERENCE = (1, 0, 2)
OUTCOMES = ("win", "loss", "draw", "continue")
OUTCOME_RANK = {"loss": 0, "draw": 1, "continue": 2, "win": 3}
UPGRADE_RESERVE = 150
BELL_CHANCES = (50, 70, 90, 100)
COOL_OFF_VALUES = ((8, 3), (8, 2), (8, 1), (10, 1))
CHECK_EXTRA_CHANCES = (0, 30, 60, 90)
PAIR_REDUCTION_CHANCES = (0, 10, 25, 50)
SMASH_CARD_BONUS = ("", "50% 概率补 1 张查验", "补 1 张查验", "补 2 张查验")
COIN_SPEED = (100, 50, 25, 10)
RESET_CHECK_CHANCES = (0, 25, 50, 100)
SETTLEMENT_BLOCKS = {
    "rule": "当前梵诡的结算方式还没有确认。",
    "reverse_order": "当前由梵先选杯，常规选杯概率暂不可用。",
    "player_drink_effect": "你的饮酒效果尚未确认，暂不能判断哪杯安全。",
    "femme_drink_effect": "梵的饮酒效果尚未确认，暂不能估算胜率。",
    "redirect_with_reverse": "醉意转移与恶魔谕令同时生效，结算结果暂不能估算。",
    "card_effect": "当前酒诡的结算效果尚未确认。",
    "card_selection": "当前酒诡改变了选杯方式，正在等游戏给出下一步。",
}


def match_budget(coins):
    return max(0, coins - UPGRADE_RESERVE) if type(coins) is int else 0


def can_spend(coins, cost):
    return type(cost) is int and 0 <= cost <= match_budget(coins)


@dataclass(frozen=True)
class CupDecision:
    name: str
    selection: Fraction
    win: Fraction
    loss: Fraction
    draw: Fraction
    ongoing: Fraction
    preferred: bool
    strengths: tuple[int, ...]
    strength_source: str
    bounds: tuple[tuple[Fraction, Fraction], ...]
    rewards: tuple[tuple[str, str, Fraction], ...] = ()


@dataclass(frozen=True)
class CupInputs:
    placements: tuple[tuple[int, ...], ...]
    known: list[int | None]
    scoring: tuple

    @property
    def finishing_gaps(self):
        return self.scoring[0], self.scoring[1] + self.scoring[5]


@dataclass(frozen=True)
class RuleDetails:
    name: str
    effect: str
    coins: int
    refresh_cost: int
    can_refresh: bool


@dataclass(frozen=True)
class CardHint:
    label: str
    reason: str
    priority: int = 0
    action: str = ""


@dataclass(frozen=True)
class DiscardDetails:
    required: int
    selected: int | None
    hand_limit: int | None
    picks: tuple[CardHint, ...]


@dataclass(frozen=True)
class Decision:
    action: str
    explanation: str
    card: str
    card_explanation: str
    cups: tuple[CupDecision, ...] = ()
    rule: RuleDetails | None = None
    hints: tuple[CardHint, ...] = ()
    discard: DiscardDetails | None = None


def possible_cups(offers, known_cups):
    remaining = Counter(offers)
    remaining.subtract(abv for abv in known_cups if abv is not None)
    if any(count < 0 for count in remaining.values()):
        return

    unknown_slots = [index for index, abv in enumerate(known_cups) if abv is None]
    for values in set(permutations(remaining.elements())):
        cups = list(known_cups)
        for index, abv in zip(unknown_slots, values, strict=True):
            cups[index] = abv
        yield tuple(cups)


def apply_drink_adjustments(amount, adjustments):
    for kind, value in adjustments:
        if kind == "add":
            amount += value
        elif kind == "invert":
            amount = -amount
        elif kind == "multiply" and amount > 0:
            amount = int(amount * value)
    return amount


def settlement_outcome(player_busts, femme_busts):
    if player_busts:
        return "draw" if femme_busts else "loss"
    return "win" if femme_busts else "continue"


@lru_cache(maxsize=2048)
def drink_outcome_parts(own_raw, other_raw, player_gap, femme_gap, player_current, femme_current,
                        femme_reverse, overkill_margin, blessing_drop, player_effects, femme_effects):
    other_drinks = other_raw if isinstance(other_raw, tuple) else (other_raw,)
    own = max(-player_current, apply_drink_adjustments(own_raw, player_effects)) if own_raw is not None else 0
    if femme_reverse and not any(kind == "invert" for kind, _ in femme_effects):
        femme_effects = (("invert", 0),) + femme_effects
    other = max(-femme_current, sum(apply_drink_adjustments(amount, femme_effects) for amount in other_drinks))
    if own > 0 and any(kind == "redirect" for kind, _ in player_effects):
        own, other = 0, other + own
    own_gap = player_gap - blessing_drop if own_raw is not None and own_raw <= sum(other_drinks) else player_gap
    own_loses = own >= own_gap
    other_loses = other >= femme_gap + overkill_margin
    if overkill_margin and femme_gap <= other < femme_gap + overkill_margin:
        other = max(-femme_current, femme_gap - 6)
    outcome = settlement_outcome(own_loses, other_loses)
    shift = other * player_gap - own * femme_gap if outcome == "continue" else 0
    after = player_current + own
    margin = own_gap - own
    penalty = 60 if own >= 0 and margin <= 1 else 15 if own >= 0 and margin <= 3 else 0
    score = -1000 if own_loses else (1000 if other_loses else 0) + 4 * other - after - penalty
    return outcome, shift, after, score


def rate_placements(placements, player_gap, femme_gap, player_current=0, femme_current=0,
                    femme_reverse=False, overkill_margin=0, blessing_drop=0, player_effects=(), femme_effects=(),
                    *, smash=False, bell_success=None, try_two=False):
    outcomes = [Counter() for _ in CUP_LABELS]
    guaranteed = [Counter() for _ in CUP_LABELS]
    possible = [Counter() for _ in CUP_LABELS]
    strengths = [Counter() for _ in CUP_LABELS]
    progress = [0 for _ in CUP_LABELS]
    scores = [0 for _ in CUP_LABELS]
    after_total = [0 for _ in CUP_LABELS]
    params = (player_gap, femme_gap, player_current, femme_current, femme_reverse, overkill_margin,
              blessing_drop, tuple(player_effects), tuple(femme_effects))
    bell_weights = None
    if try_two and bell_success is not None:
        chance = Fraction(bell_success)
        bell_weights = chance.denominator - chance.numerator, chance.numerator
    for cups in placements:
        for index, own in enumerate(cups):
            strengths[index][own] += 1
            others = tuple(amount for other_index, amount in enumerate(cups) if other_index != index)
            branches = [(1, others)]
            if try_two:
                if bell_weights is None:
                    branches = [(1, (*others, others))]
                else:
                    branches = [(bell_weights[0], others), (bell_weights[1], (others,))]
            for weight, responses in branches:
                if not weight:
                    continue
                results = [drink_outcome_parts(None if smash else own, other, *params) for other in responses]
                outcome, shift, after, score = min(results, key=lambda branch: (OUTCOME_RANK[branch[0]], branch[3]))
                observed = {branch[0] for branch in results}
                for possible_outcome in observed:
                    possible[index][possible_outcome] += weight
                if len(observed) == 1:
                    guaranteed[index][outcome] += weight
                outcomes[index][outcome] += weight
                progress[index] += shift * weight
                after_total[index] += after * weight
                scores[index] += score * weight

    ratings = []
    for index, counts in enumerate(outcomes):
        if not counts:
            return None
        total = counts.total()
        rating = {outcome: Fraction(counts[outcome], total) for outcome in OUTCOMES}
        rating["bounds"] = tuple((Fraction(guaranteed[index][outcome], total),
                                  Fraction(possible[index][outcome], total)) for outcome in OUTCOMES)
        # Progress is the difference between the fractions of both remaining limits consumed.
        rating["progress"] = (Fraction(progress[index], player_gap * femme_gap * total)
                              if progress[index] else Fraction(0))
        rating["score"] = Fraction(scores[index], total)
        rating["after"] = Fraction(after_total[index], total)
        rating["strengths"] = tuple(sorted(strengths[index]))
        rating["strength_odds"] = tuple((abv, Fraction(strengths[index][abv], strengths[index].total()))
                                        for abv in rating["strengths"])
        rating["femme_reverse"] = femme_reverse
        ratings.append(rating)
    return ratings


def rate_cups(offers, known_cups, *score_inputs):
    return rate_placements(possible_cups(offers, known_cups), *score_inputs)


def cup_score(rating):
    bust = rating["loss"] + rating["draw"]
    if rating["femme_reverse"]:
        return -bust, rating["win"], -rating["after"], rating["score"]
    return -bust, rating["win"], rating["score"], -rating["after"]


def check_target(inputs, best, slots=CUP_PREFERENCE, extra_percent=0):
    target = None
    hidden = tuple(i for i in slots if inputs.known[i] is None)
    for index in hidden:
        other_slots = [other for other in hidden if other != index]
        chance = Fraction(extra_percent, 100) if other_slots else Fraction(0)
        branches = [((index,), 1 - chance)]
        branches.extend(((index, other), chance / len(other_slots)) for other in other_slots if chance)
        expected = [Fraction(0) for _ in best]
        for observed, branch_weight in branches:
            by_strength = {}
            for placement in inputs.placements:
                evidence = tuple(placement[i] for i in observed)
                by_strength.setdefault(evidence, []).append(placement)
            for group in by_strength.values():
                score = max(map(cup_score, rate_placements(group, *inputs.scoring)))
                weight = branch_weight * Fraction(len(group), len(inputs.placements))
                for metric, value in enumerate(score):
                    expected[metric] += value * weight
        if tuple(expected) > best:
            target, best = index, tuple(expected)
    return target


def side_status(state, side):
    status = state.get(side)
    if isinstance(status, dict) and all(type(status.get(key)) is int for key in ("intoxication", "limit")):
        current, limit = status["intoxication"], status["limit"]
        if 0 <= current < limit:
            return current, limit - current
    return None


def read_hand(state):
    hand = state.get("hand")
    if not isinstance(hand, list):
        return []
    return [
        (card.get("slot", index), card)
        for index, card in enumerate(hand, 1)
        if isinstance(card, dict) and type(card.get("slot", index)) is int
    ]


def can_refresh_hand(cards, player):
    regular = [card for card in cards if card.get("id") not in LIVERS | BAD_BUZZ]
    if not regular or not player or player[1] < 8 or any(card.get("face_down") for card in regular):
        return False
    active_ids = {card.get("id") for card in regular if not card.get("sealed")}
    if 4 in active_ids and active_ids.intersection({5, 9}):
        return False
    values = [card_value(card) for card in regular if not card.get("sealed")]
    return not values or (max(values) <= 75 and sum(values) <= 64 * len(values))


def rule_risk(rule, offer, state):
    severity = rule.severity
    reason = rule.effect
    hand = [card for _, card in read_hand(state) if not card.get("face_down")]
    player, femme = (side_status(state, side) for side in ("player", "femme"))
    own_gap = player[1] if player else None
    other_gap = femme[1] if femme else None
    regular = [card for card in hand if card.get("id") not in LIVERS | BAD_BUZZ]
    if rule.key == "chaos" and can_refresh_hand([card for _, card in read_hand(state)], player):
        return 25, reason + "当前醉意空间充足，手牌适合重抽，可以接受这次换牌。"
    if rule.key in ("chaos", "limit", "hangover", "tax"):
        values = [card_value(card) for card in regular]
        if len(values) >= 2 and sum(values) >= 65 * len(values):
            severity += 10
            reason += "目前有值得保留或使用的手牌。"
        elif not values or sum(values) <= 45 * len(values):
            severity -= 15
            reason += "眼下可依赖的手牌较少。"
    if rule.key == "fog" and player:
        current, gap = player
        increase = offer.get("threshold_increase")
        if type(increase) is not int or increase <= 0:
            match = re.search(r"[+＋]\s*(\d+)", offer.get("description") or "")
            increase = int(match[1]) if match else 20
        requirements = [
            card["required_intoxication"] for card in regular
            if not card.get("sealed") and not card.get("percentage_requirement")
            and type(card.get("required_intoxication")) is int
            and card["required_intoxication"] <= current
        ]
        blocked = [need + increase for need in requirements if need + increase > current]
        if blocked:
            earliest = min(blocked)
            severity = 90 if len(blocked) * 2 >= len(requirements) and earliest * 4 >= (current + gap) * 3 else 60
            reason = f"脑雾增加 {increase} 点用牌门槛，挡住 {len(blocked)} 张当前醉意达标的牌。"
            reason += f"其中最早要到 {earliest} 醉意才能用。"
            if earliest >= current + gap:
                reason += "这个门槛已达到或超过你的上限。"
        else:
            uncertain = any(card.get("percentage_requirement") for card in regular)
            severity = 68 if uncertain else 52
            reason = f"脑雾增加 {increase} 点用牌门槛。已读到的固定门槛手牌眼下没有因此失去使用机会。"
    if own_gap is not None and other_gap is not None:
        if rule.key in ("double", "triple", "hell", "sudden", "armageddon"):
            if own_gap <= 9 < other_gap:
                severity += 10
                reason += f"你只剩 {own_gap} 点空间，比梵更怕烈酒。"
            elif other_gap <= 9 < own_gap:
                severity -= 22
                reason += f"梵只剩 {other_gap} 点空间，烈酒也可能帮你收尾。"
        elif rule.key == "asta" and femme:
            if femme[0] >= 10:
                severity += 16
                reason += f"梵现在有 {femme[0]} 醉意，减半会丢掉不少进度。"
            elif femme[0] <= 4:
                severity -= 12
        elif rule.key == "femme_blessing" and own_gap <= 10:
            severity += 32
            reason += f"你只剩 {own_gap} 点空间。"
        elif rule.key == "last_call" and other_gap <= 9:
            severity += 15
            reason += "梵已接近上限，原本能收尾的酒可能只会触发回退。"
    return min(100, severity), reason


def advise_rule(state):
    proposal = state.get("rule")
    if not isinstance(proposal, dict) or not all(type(proposal.get(key)) is int and proposal[key] >= 0
                                                for key in ("coins", "refresh_cost")):
        return Decision("等待读取规则", "正在读取提案、金币余额和更改费用。", "", "")

    coins, cost = proposal["coins"], proposal["refresh_cost"]
    offers = [proposal]
    if isinstance(proposal.get("partner"), dict):
        offers.append(proposal["partner"])
    names, effects, risks = [], [], []
    for offer in offers:
        rule = find_rule(offer)
        name = offer.get("name") or (rule.names[0] if rule else "未知规则")
        names.append(name)
        effect = offer.get("description") or (rule.effect if rule else "请以游戏内说明为准。")
        effects.append(f"{name}  {effect}" if len(offers) > 1 else effect)
        if rule:
            risks.append(rule_risk(rule, offer, state))

    can_refresh = cost <= coins and proposal.get("can_refresh") is not False
    details = RuleDetails(" ＋ ".join(names), "\n".join(effects), coins, cost, can_refresh)
    action = "接受规则"
    if not can_refresh:
        reason = "金币不足以刷新。" if cost > coins else "当前刷新按钮不可用。"
    elif not can_spend(coins, cost):
        reason = f"付费刷新会占用局后升级资金。当前对局可花 {match_budget(coins):,} 金币，建议接受。"
    elif not risks:
        reason = "当前提案未识别，建议保留金币，先核对游戏内规则说明。"
    else:
        severity, reason = max(risks, key=lambda risk: risk[0])
        if len(risks) > 1:
            if min(risk[0] for risk in risks) >= 45:
                severity = min(100, severity + 10)
            reason += "两条规则会一起生效，建议按整组决定。"
        elif len(offers) > 1:
            reason += "同组另有一条尚未识别的规则。"
        if severity >= (90 if cost else 70):
            action = "更改（刷新）"
            reason += "建议花金币换一组规则。" if cost else "当前可免费更改，建议换一组。"
        else:
            reason += "建议保留金币。"
    return Decision(action, reason, "", "", rule=details)


def card_label(slot, card):
    name = "盖牌" if card.get("face_down") else card.get("name") or "未知牌"
    rank = card.get("effective_rank") if card.get("usable") is True else None
    level = (" Lv.MAX" if rank == 3 else f" Lv.{rank + 1}") if type(rank) is int and 0 <= rank <= 3 else ""
    return f"第 {slot} 张「{name}」{level}"


def clamp_drink_strength(amount):
    return max(-99, min(99, amount))


def changed_strength(original, edit):
    if edit.get("before") not in (None, original):
        return None
    after, multiplier = edit.get("after"), edit.get("multiplier")
    if type(multiplier) is int and 2 <= multiplier <= 5:
        if original is None:
            return after if type(after) is int else None
        estimate = clamp_drink_strength(original * multiplier)
        return estimate if after in (None, estimate) else None
    return after if type(after) is int else None


def public_bottle_placements(state, known):
    drinks = state.get("public_drinks") or ()
    if len(drinks) != 3 or state.get("unresolved_glass_change") is True:
        return None
    if any(not isinstance(drink, dict) or type(drink.get("id")) is not int
           or (type(drink.get("abv")) is not int
               and not (drink.get("abv") is None and drink.get("dynamic") is True)) for drink in drinks):
        return None
    bottles = [(drink["id"], drink.get("abv"), drink_reward_id(drink)) for drink in drinks]
    identities = state.get("known_drinks") or (None,) * 3
    if len(identities) != 3:
        return None
    placements = tuple(set(permutations(bottles)))
    for edit in state.get("glass_changes") or ():
        if not isinstance(edit, dict):
            return None
        slot, card = edit.get("slot"), edit.get("card_id")
        if card not in (4, 8) or type(slot) is not int or not 1 <= slot <= 3:
            return None
        index = slot - 1
        revealed = edit.get("drink_id")
        if card == 8 and type(revealed) is not int:
            return None
        changed = []
        for row in placements:
            identity, abv, reward = row[index]
            if edit.get("before_drink_id") not in (None, identity):
                continue
            after = changed_strength(abv, edit)
            if after is None:
                if abv is not None or card == 8:
                    continue
                if type(edit.get("before")) is int:
                    after = changed_strength(edit["before"], edit)
            if card == 8:
                identity, reward = revealed, None
            elif revealed is not None and revealed != identity:
                continue
            changed.append(row[:index] + ((identity, after, reward),) + row[index + 1:])
        placements = changed
    result = []
    for row in placements:
        if not all((known[i] is None or abv in (None, known[i]))
                   and (identities[i] is None or identities[i] == identity) for i, (identity, abv, _) in enumerate(row)):
            continue
        result.append(tuple((identity, known[i] if abv is None else abv, reward)
                            for i, (identity, abv, reward) in enumerate(row)))
    return result


def cup_scoring(state):
    player, femme = (side_status(state, side) for side in ("player", "femme"))
    if not player or not femme:
        return None
    overkill = state.get("femme_overkill_margin")
    blessing = state.get("player_blessing_drop")
    player_effects = drink_adjustments(state.get("player_drink_effects"))
    femme_effects = drink_adjustments(state.get("femme_drink_effects"))
    if player_effects is None or femme_effects is None:
        return None
    return (player[1], femme[1], player[0], femme[0], state.get("femme_reverse") is True,
            overkill if type(overkill) is int and overkill > 0 else 0,
            blessing if type(blessing) is int and blessing > 0 else 0, player_effects, femme_effects)


def cup_inputs(state):
    scoring = cup_scoring(state)
    offers = state.get("offers")
    known = state.get("known_cups", [None, None, None])
    if not scoring or not isinstance(known, list) or len(known) != 3:
        return None
    if any(abv is not None and type(abv) is not int for abv in known):
        return None
    if all(abv is not None for abv in known):
        return CupInputs((tuple(known),), known, scoring)
    public = public_bottle_placements(state, known)
    if public is not None:
        strengths = tuple(tuple(abv for _, abv, _ in row) for row in public)
        if all(all(type(abv) is int for abv in row) for row in strengths):
            return CupInputs(strengths, known, scoring)
        return None
    if (state.get("unresolved_glass_change") is True or not isinstance(offers, list)
            or len(offers) != 3 or any(type(abv) is not int for abv in offers)):
        return None
    edits = state.get("glass_changes") or []
    if not edits:
        return CupInputs(tuple(possible_cups(offers, known)), known, scoring)
    placements = tuple(possible_cups(offers, [None] * 3))
    for edit in edits:
        if not isinstance(edit, dict):
            return None
        slot = edit.get("slot")
        if type(slot) is not int or not 1 <= slot <= 3:
            return None
        index = slot - 1
        placements = tuple(
            cups[:index] + (after,) + cups[index + 1:] for cups in placements
            if (after := changed_strength(cups[index], edit)) is not None
        )
    compatible = tuple(cups for cups in placements if all(abv is None or cups[index] == abv
                                                          for index, abv in enumerate(known)))
    return CupInputs(compatible, known, scoring)


def drink_adjustments(records):
    result = []
    for item in records or ():
        if not isinstance(item, dict):
            return None
        kind, value = item.get("kind"), item.get("value")
        if kind == "add" and type(value) is int:
            result.append((kind, value))
        elif kind == "multiply" and type(value) in (int, float) and 0 <= value <= 100:
            result.append((kind, value))
        elif kind in ("invert", "redirect"):
            result.append((kind, 0))
        else:
            return None
    return tuple(result)


def strength_source(known, strengths, changed):
    if known is not None:
        return "改酒" if changed else "已查"
    return "推断" if len(strengths) == 1 else ""


def drink_reward_values(state):
    player = side_status(state, "player")
    if not player:
        return {}
    _, gap = player
    cards = [card for _, card in read_hand(state) if not card.get("face_down")]
    held = Counter(card.get("id") for card in cards if not card.get("sealed"))
    values = {}
    if sum(player) > 10:
        if held[4] < (4 if held[5] and sum(player) > 46 else 2):
            values[4] = 3 if held[5] or held[9] else 2
        if not held[5]:
            values[5] = 3 if held[4] else 1
    if not held[6]:
        values[6] = 4 if gap <= 12 else 3
    if not held[7] and not (held.keys() & LIVERS):
        values[7] = 2 if gap <= 15 or held[2] else 1
    if not held[8]:
        values[8] = 1
    if not held[9]:
        values[9] = 3 if held[4] or gap <= 8 else 1
    if not held[10] and (not cards or can_refresh_hand(cards, player)):
        values[10] = 1
    return values


def build_drink_odds(state, known):
    drinks = state.get("public_drinks") or []
    placements = public_bottle_placements(state, known)
    if not placements or any(abv is None for row in placements for _, abv, _ in row):
        return None
    values = drink_reward_values(state)
    names = {drink["id"]: drink.get("name") or "这杯酒" for drink in drinks}
    slots = []
    for index in range(3):
        counts = Counter((row[index][0], row[index][2]) for row in placements if row[index][2] is not None)
        expected = Fraction(sum(values.get(card, 0) * count for (_, card), count in counts.items()), len(placements))
        details = tuple((names[identity], TRICK_NAMES[card], Fraction(count, len(placements)))
                        for (identity, card), count in sorted(counts.items()))
        slots.append((expected, details))
    return slots


def cup_decision(stage, state, ratings, inputs):
    known = inputs.known
    scores = list(map(cup_score, ratings))
    best = max(scores)
    best_indexes = [index for index in CUP_PREFERENCE if scores[index] == best]
    preferred = best_indexes[0]
    build = (build_drink_odds(state, known)
             if stage in ("offer", "cards", "pick") or (state.get("trick") or {}).get("id") == 5 else None)
    build_reason = ""
    if build and best[:2] == (0, 0):
        values = tuple(value for value, _ in build)
        current, gap = side_status(state, "player")
        baseline = ratings[preferred]["after"]
        capacity = current + gap
        choices = [index for index in CUP_PREFERENCE if scores[index][:2] == best[:2] and
                   (scores[index] == best or (ratings[index]["after"] <= baseline + min(5, gap // 6)
                                             and capacity - max(ratings[index]["strengths"]) - current >= 8))]
        highest = max(values[index] for index in choices)
        if highest:
            best_build_score = max(scores[index] for index in choices if values[index] == highest)
            best_indexes = [index for index in choices if values[index] == highest and scores[index] == best_build_score]
            preferred = best_indexes[0]
            drops = "，".join(f"{float(chance):.0%} 喝到{drink}，下次抽牌拿「{card}」"
                             for drink, card, chance in build[preferred][1])
            build_reason = f"选{CUP_LABELS[preferred]}预计{drops}。"
    preferred_name = CUP_LABELS[preferred]
    odds = ratings[preferred]
    changed = {change["slot"] for change in state.get("glass_changes") or [] if isinstance(change, dict)
               and type(change.get("slot")) is int}
    cups = tuple(
        CupDecision(name, Fraction(1, len(best_indexes)) if index in best_indexes else Fraction(0),
                    row["win"], row["loss"], row["draw"], row["continue"], index == preferred, row["strengths"],
                    strength_source(known[index], row["strengths"], index + 1 in changed),
                     row["bounds"], build[index][1] if build else ())
        for index, (name, row) in enumerate(zip(CUP_LABELS, ratings, strict=True))
    )
    action = f"选{preferred_name}"
    if len(best_indexes) > 1:
        tied = "、".join(CUP_LABELS[index] for index in sorted(best_indexes))
        explanation = f"{tied}同分，推荐{preferred_name}。"
    else:
        explanation = f"{preferred_name}在当前局面下的评分最高。"
    if odds["femme_reverse"]:
        same_outcome = [row for row in ratings if row["loss"] + row["draw"] == odds["loss"] + odds["draw"]
                        and row["win"] == odds["win"]]
        if any(row["after"] > odds["after"] for row in same_outcome):
            explanation += "爆醉风险和胜算相同时，优先让自己少涨醉意。"
    if odds["win"] == 1:
        explanation = f"按当前结算，直接选{preferred_name}可收尾。{explanation}"
    elif build_reason:
        explanation = build_reason + ("这几杯同样安全。" if len(best_indexes) > 1 else "")
    elif changed and len(odds["strength_odds"]) > 1:
        strengths = "，".join(f"{float(chance):.0%} 为 {abv:+d}" for abv, chance in odds["strength_odds"])
        explanation += f"按改酒后的公开信息，{preferred_name}酒强预计{strengths}。"
    if stage == "offer":
        card = "暂不出牌"
        card_reason = "先决定是否锁定酒组。"
        risk = odds["loss"] + odds["draw"]
        chance = odds["win"]
        cost = state.get("drink_refresh_cost")
        wallet = (state.get("wallet") or {}).get("coins")
        can_change = state.get("can_change") is True
        free = type(cost) is int and cost == 0
        price = "免费" if free else f"{cost:,} 金币" if type(cost) is int else "费用待读取"
        reason = f"直接喝的爆醉风险约 {float(risk):.0%}，本回合胜算约 {float(chance):.0%}。换酒费用 {price}。"
        poor_trade = (not build_reason and free and state.get("drink_refresh_count") == 0 and risk == chance == 0
                      and odds["progress"] <= -Fraction(1, 4))
        danger_threshold = Fraction(1, 3) if free else Fraction(1, 2)
        worth_refreshing = (risk >= danger_threshold and risk > chance) or poor_trade
        rescue = safe_offer_card(state, inputs, price_to_beat=cost if can_change else None) if risk else None
        if rescue:
            slot, rescue_card, fee, after = rescue
            label = card_label(slot, rescue_card)
            fee_text = f"用牌消耗 {fee:,} 金币。" if fee else "用牌免费。"
            plan = f"游戏已确认{label}满足用牌条件。锁定后先用它，预计可把爆醉风险降至 0%。{fee_text}"
            if after["win"]:
                plan += f"预计本回合胜算约 {float(after['win']):.0%}。"
            return Decision("锁定酒组，先用保命牌", reason + plan, f"锁定后用{label}", "锁定后会复核可用状态和杯位。", cups)
        if can_change and worth_refreshing and can_spend(wallet, cost):
            if poor_trade:
                reason += "这组酒会明显压缩你的醉意空间，建议免费换一次。"
            return Decision("刷新酒组", reason, card, card_reason, cups)
        if not can_change and risk:
            reason += "当前无法换酒。"
        elif can_change and worth_refreshing:
            reason += f"这次付费会占用升级资金，对局可花 {match_budget(wallet):,} 金币。"
        if risk == 1:
            return Decision("当前酒组直接喝会爆醉", reason, card, card_reason, cups)
        return Decision("锁定这组酒", reason + (build_reason or f"洗牌后默认{action}。"), card, card_reason, cups)

    return Decision(action, explanation, "不用牌", "已进入选杯阶段。", cups)


def keep_score(card, player, femme, danger):
    card_id = card.get("id")
    value = card_value(card)
    current, gap = player or (0, 0)
    limit = current + gap
    why = "本局面的保留价值较低。"
    if card.get("face_down"):
        return value, "盖牌，保留价值按未知牌估计。"
    if card_id in BAD_BUZZ:
        return value, "会增加饮酒获得的醉意。"
    if card_id in LIVERS:
        return value, "保留可减轻后续饮酒的醉意。"
    if card_id == 1:
        why = "查验可用来识别危险杯。"
    if card_id == 2 and player:
        value += 8 if current < gap else -12
        why = "现在醉意偏高，连喝两杯的空间少。" if current >= gap else why
    if card_id == 3 and gap <= 8:
        value += 15
    if card_id == 6 and danger:
        value += 15
    if card_id == 9 and femme and femme[1] <= 12:
        value += 20
    need = card.get("required_intoxication")
    if player and type(need) is int and not card.get("percentage_requirement"):
        if need >= limit:
            return value - 30, "当前上限内达不到这张牌的醉意门槛。"
        if need > current:
            value -= 5
            why = "当前还没到这张牌的使用门槛。"
    if card.get("sealed"):
        value -= 10
        why = "这张牌目前被封印。"
    return value, why


def advise_discard(state):
    hand = read_hand(state)
    data = state.get("discard") or {}
    hand_limit = state.get("hand_limit")
    overflow = max(0, len(hand) - hand_limit) if type(hand_limit) is int else 0
    required = data.get("required")
    if type(required) is not int or required <= 0:
        required = overflow
    if not required or not hand:
        return Decision("等待读取弃牌", "正在读取要弃的数量和可选手牌。", "", "")

    player, femme = (side_status(state, side) for side in ("player", "femme"))
    discardable = data.get("available_slots")
    options = set(discardable) if isinstance(discardable, list) else None
    scores = []
    visible_ids = Counter(card.get("id") for _, card in hand if not card.get("face_down") and not card.get("sealed"))
    keep_blessings = 0
    if player and sum(player) > 10 and visible_ids[4] and (visible_ids[4] >= 2 or visible_ids[5] or visible_ids[9]):
        keep_blessings = 4 if 5 in visible_ids and sum(player) > 46 else 2
    for slot, card in hand:
        value, why = keep_score(card, player, femme, False)
        if card.get("id") == 4 and keep_blessings and not card.get("sealed"):
            value, why = 89, "留作叠加强化，可以接错乱之钟或呕吐之吻。"
        scores.append((value, slot, card, why))
    duplicates = Counter()
    ranked = []
    already_selected = set(data.get("selected_slots") or ())
    for value, slot, card, why in sorted(scores, key=lambda item: (-item[0], item[1])):
        card_id = card.get("id")
        if card_id is not None and not card.get("face_down"):
            copies = duplicates[card_id]
            duplicates[card_id] += 1
            stacked_blessing = card_id == 4 and copies < keep_blessings and not card.get("sealed")
            if copies and card_id not in LIVERS | BAD_BUZZ and not stacked_blessing:
                value *= Fraction(3, 5) if copies == 1 else Fraction(7, 20)
                why = "重复牌，优先留同类中当前更有用的一张。"
        if options is None or slot in options:
            ranked.append((value, slot not in already_selected, slot, CardHint(card_label(slot, card), why)))
    ranked.sort()
    picked = ranked[:required]
    picks = tuple(item[3] for item in picked)
    selected = data.get("selected")
    selected = selected if type(selected) is int and selected >= 0 else None
    details = DiscardDetails(required, selected, hand_limit, picks)
    if len(picks) < required:
        return Decision("等待读取可弃手牌", "目前读到的可弃手牌数量不足。", "", "", discard=details)
    explanation = "按下列牌位凑齐整组再确认。"
    if len(already_selected) == len(picked) and already_selected == {item[2] for item in picked}:
        explanation = "已勾选推荐的牌，可以确认弃牌。"
    elif selected:
        explanation = "对照下列完整弃牌名单检查已勾选的牌。"
    return Decision(f"建议弃 {required} 张", explanation, "", "", discard=details)


def combo_rank(card):
    rank = card.get("effective_rank")
    return rank if type(rank) is int and 0 <= rank <= 3 else 0


def rescue_card_ratings(inputs, card_id, rank):
    scores = inputs.scoring
    if card_id == 3:
        drop, limit_cost = COOL_OFF_VALUES[rank]
        current = max(0, scores[2] - drop)
        gain = scores[2] - current - limit_cost
        if gain > 0:
            return rate_placements(inputs.placements, scores[0] + gain, scores[1], current, *scores[3:])
    elif card_id == 6:
        return rate_placements(inputs.placements, *scores, smash=True)
    elif card_id == 9 and not scores[4] and not scores[6]:
        return rate_placements(inputs.placements, *scores[:7], scores[7] + (("redirect", 0),), scores[8])
    return None


def safe_offer_card(state, inputs, price_to_beat):
    wallet = state.get("wallet") or {}
    fee = wallet.get("trick_cost")
    if not can_spend(wallet.get("coins"), fee):
        return None
    if type(price_to_beat) is int and fee > price_to_beat:
        return None

    choices = []
    evaluated = set()
    for slot, card in read_hand(state):
        card_id = card.get("id")
        if (card_id not in (3, 6, 9) or card.get("face_down") or card.get("sealed")
                or card.get("offer_usable") is not True):
            continue
        rank = combo_rank(card)
        if (card_id, rank) in evaluated:
            continue
        evaluated.add((card_id, rank))
        rows = rescue_card_ratings(inputs, card_id, rank)
        if not rows:
            continue
        best = max(rows, key=cup_score)
        if not (best["loss"] or best["draw"]):
            choices.append((slot, card, fee, best))
    return max(choices, key=lambda candidate: cup_score(candidate[3]), default=None)


def blessing_plan(state, inputs, count, multiplier, bell_rank, kiss, *, targets=CUP_PREFERENCE, aimed=False):
    if not inputs or not inputs.placements or not count or inputs.scoring[4] or inputs.scoring[6]:
        return None
    if any(kind == "redirect" for kind, _ in inputs.scoring[7]):
        return None
    wallet = state.get("wallet") or {}
    coins, fee = wallet.get("coins"), wallet.get("trick_cost")
    if type(fee) is not int or fee < 0:
        return None
    choices = [(None, {})]
    if type(bell_rank) is int and 0 <= bell_rank <= 3:
        choices.append((5, {"try_two": True, "bell_success": Fraction(BELL_CHANCES[bell_rank], 100)}))
    if kiss:
        choices.append((9, {}))

    assessments = {}
    def assess(marked, own, finish, options):
        key = marked, finish
        if key in assessments:
            return assessments[key][own]
        factors = tuple(multiplier ** marked.count(i) for i in range(3))
        placements = tuple(tuple(clamp_drink_strength(abv * factors[i]) if factors[i] != 1 else abv for i, abv in enumerate(row))
                           for row in inputs.placements)
        scoring = inputs.scoring
        if finish == 9:
            scoring = (*scoring[:7], scoring[7] + (("redirect", 0),), scoring[8])
        rows = rate_placements(placements, *scoring, **options)
        assessments[key] = tuple((-(row["loss"] + row["draw"]), row["win"]) for row in rows)
        return assessments[key][own]

    def affordable(cards):
        return can_spend(coins, fee * max(0, cards - aimed))

    baseline = max(assess((), own, finish, options) for finish, options in choices
                   if affordable(int(finish is not None)) for own in CUP_PREFERENCE)
    if baseline == (0, 1) and not aimed:
        return None

    plan = None
    best = (Fraction(-2), Fraction(0)) if aimed else baseline
    for finish, options in choices:
        needed = int(finish is not None)
        for own in CUP_PREFERENCE:
            slots = (own,) if finish == 9 else tuple(i for i in CUP_PREFERENCE if i != own)
            for used in range(1, min(count, 4) + 1):
                if not affordable(used + needed):
                    break
                for marked in combinations_with_replacement(slots, used):
                    first = next((i for i in marked if i in targets), None)
                    if first is None:
                        continue
                    outcome = assess(marked, own, finish, options)
                    if outcome <= best:
                        if outcome != best or not plan or used + needed >= plan[0]:
                            continue
                    elif outcome[1] <= 0 and not aimed:
                        continue
                    best = outcome
                    steps = (first,) + tuple(i for pos, i in enumerate(marked) if pos != marked.index(first))
                    plan = used + needed, steps, finish, own, best[1], -best[0]
    return plan


def blessing_instructions(plan):
    _, targets, finish, own, chance, risk = plan
    counts = Counter(targets)
    steps = "，".join(f"强化{CUP_LABELS[i]}" + (f" {n} 次" if n > 1 else "") for i, n in counts.items())
    if finish:
        steps += f"，再用「{TRICK_NAMES[finish]}」"
    steps += f"，自己选{CUP_LABELS[own]}"
    explanation = f"按当前公开信息，本轮收尾胜算约 {float(chance):.0%}。"
    if risk:
        explanation += f"仍有约 {float(risk):.0%} 的爆醉或同归风险。"
    return steps, explanation


def check_before_blessing(state, inputs, blessings, bell_rank, kiss, win):
    target = next((i for i in CUP_PREFERENCE if inputs.known[i] is None), None)
    if target is None:
        return None
    branches = {}
    for row in inputs.placements:
        branches.setdefault(row[target], []).append(row)
    if len(branches) < 2:
        return None
    wallet = state.get("wallet") or {}
    fee = wallet.get("trick_cost")
    coins = wallet.get("coins")
    if not can_spend(coins, fee):
        return None
    after_check = state | {"wallet": wallet | {"coins": coins - fee}} if fee else state
    expected = Fraction(0)
    for placements in branches.values():
        narrowed = replace(inputs, placements=tuple(placements))
        plan = blessing_plan(after_check, narrowed, len(blessings), blessings[0] + 2, bell_rank, kiss)
        if plan and not plan[5]:
            expected += len(placements) * plan[4]
        else:
            best = max(rate_placements(placements, *inputs.scoring), key=cup_score)
            if not (best["loss"] or best["draw"]):
                expected += len(placements) * best["win"]
    chance = expected / len(inputs.placements)
    if chance > win:
        return target, chance


def choose_pair(inputs, slots, selected=()):
    assignments = inputs.placements
    own_gap, femme_gap = inputs.finishing_gaps
    _, _, _, _, reverse, _, blessing, player_effects, femme_effects = inputs.scoring
    if reverse and not any(kind == "invert" for kind, _ in femme_effects):
        femme_effects = (("invert", 0),) + femme_effects
    redirect = any(kind == "redirect" for kind, _ in player_effects)
    pairs = [pair for pair in combinations(CUP_PREFERENCE, 2)
             if set(selected).issubset(pair) and all(index in slots or index in selected for index in pair)]
    if not assignments or not pairs:
        return None

    def score(pair):
        left, right = pair
        third = 3 - left - right
        losses, wins, estimate = 0, 0, 0
        for cups in assignments:
            a = apply_drink_adjustments(cups[left], player_effects)
            b = apply_drink_adjustments(cups[right], player_effects)
            other = apply_drink_adjustments(cups[third], femme_effects)
            if redirect:
                other += max(0, a) + max(0, b)
                a, b = min(0, a), min(0, b)
            risk = max(0, a, b, a + b)
            loses = risk >= own_gap - blessing
            wins += not loses and other >= femme_gap
            losses += loses
            estimate += risk
        return losses, -wins, estimate

    best = min(pairs, key=score)
    losses, negative_wins, _ = score(best)
    return best, Fraction(losses, len(assignments)), Fraction(-negative_wins, len(assignments))


def flip_play(assignments, scores, slots=CUP_PREFERENCE):
    options = []
    for index in slots:
        outcomes = []
        for strength in (-3, 9):
            modified = [tuple(strength if position == index else value for position, value in enumerate(cups))
                        for cups in assignments]
            outcomes.append(max(rate_placements(modified, *scores), key=cup_score))
        risk = sum(outcome["loss"] + outcome["draw"] for outcome in outcomes) / 2
        wins = sum(outcome["win"] for outcome in outcomes) / 2
        progress = sum(outcome["progress"] for outcome in outcomes) / 2
        score = sum(outcome["score"] for outcome in outcomes) / 2
        options.append((index, risk, wins, progress, score))
    return max(options, key=lambda option: (-option[1], option[2], option[4]))


def advise_card_result(state):
    card_wait = state.get("card_wait")
    if card_wait in ("pair_complete", "pair_dialogue"):
        reason = "两杯都已选中，等游戏完成饮酒结算。"
        if card_wait == "pair_dialogue":
            reason = "两杯都已选中。如果游戏显示继续提示，先完成对话。"
        return Decision("等待双杯双饮结算", reason, "", "")
    known = state.get("known_cups") or ()
    revealed = "、".join(f"{name} {amount:+d}" for name, amount in zip(CUP_LABELS, known) if type(amount) is int)
    heading = "出牌对话中" if card_wait == "dialogue" else "酒诡演出中"
    if not state.get("unresolved_glass_change"):
        preview = advise(state | {"stage": "pick"})
        if preview.cups or preview.action.startswith("选已知安全的"):
            preferred = next((cup.name for cup in preview.cups if cup.preferred), None)
            hint = f"按当前酒强，开放选杯后可优先考虑{preferred}。" if preferred else preview.explanation
            if card_wait == "dialogue":
                hint = "完成游戏里的出牌对话后再选杯。" + hint
            elif card_wait == "selector_unavailable":
                hint = "杯策还没读到本场的选杯输入。" + hint
            elif revealed:
                heading = "酒诡结果已更新"
            return Decision(heading, hint, "", "", preview.cups)
    reason = {
        "dialogue": "如果游戏显示继续提示，先完成出牌对话。",
        "overlapping_targets": "游戏仍在交接卡牌目标，等当前可选目标确认。",
        "selector_unavailable": "杯策还没读到本场的选杯输入。",
        "glass_locked": "游戏暂时锁定杯位，开放后会更新选杯建议。",
        "no_target": "游戏当前没有开放可选目标。",
    }.get(card_wait, "等游戏重新开放手牌或选杯。")
    if state.get("unresolved_glass_change"):
        reason += " 改酒结果尚未揭晓。"
    elif revealed:
        reason += f" 已揭晓 {revealed}。"
    return Decision(heading, reason, "", "")


def advise_selected_trick(state):
    trick = state.get("trick") or {}
    cid = trick.get("id")
    name = trick.get("name") or TRICK_NAMES.get(cid) or "当前卡牌"
    label = f"「{name}」"
    if trick.get("coinflip"):
        return Decision("完成抛硬币", f"{label}会把目标杯变成水或烈酒。等结果在游戏里出现后再选饮用杯。", "", "")
    if cid is None:
        return advise_card_result(state)

    targets = trick.get("targetable") or ()
    slots = tuple(index for index in CUP_PREFERENCE if index + 1 in targets)
    if cid == 1:
        slots = tuple(index for index in slots if index + 1 not in trick.get("opened", []))
    if not slots:
        return advise_card_result(state)
    inputs = cup_inputs(state)
    assignments = inputs.placements if inputs else ()
    selected = tuple(index for index in CUP_PREFERENCE if index + 1 in trick.get("selected", []))
    target = slots[0]
    if cid == 1:
        unknown = [index for index in slots if inputs is None or inputs.known[index] is None]
        target = unknown[0] if unknown else target
        extra = trick.get("check_extra_percent")
        extra = extra if type(extra) is int and 0 <= extra <= 100 else 0
        if assignments:
            best = max(map(cup_score, rate_placements(assignments, *inputs.scoring)))
            better = check_target(inputs, best, slots, extra)
            if better is not None:
                target = better
        action = f"用「查验」查{CUP_LABELS[target]}"
        reason = "选择这只未开封的杯子揭晓酒强，接着按更新后的建议选饮用杯。"
        if extra and len(unknown) > 1:
            reason += f"本次有 {extra}% 的概率再揭晓一杯。"
    elif cid == 2:
        model_ready = state.get("standard_rules") is True or state.get("trick_settlement_known") is True
        pair = choose_pair(inputs, slots, selected) if assignments and model_ready else None
        if not pair:
            remaining = [CUP_LABELS[index] for index in slots if index not in selected]
            if len(selected) == 1 and len(remaining) == 1:
                return Decision(f"第二杯选{remaining[0]}", "这是游戏当前开放的剩余杯位，酒强信息不足。", "", "")
            if len(selected) == 1:
                return Decision("选择第二杯", "第一杯已选。当前信息不足以估算各杯的结算风险。", "", "")
            return Decision(f"{label}需选两杯", "当前信息不足以比较两杯组合的结算风险。", "", "")
        cups, risk, _ = pair
        remaining = [CUP_LABELS[index] for index in cups if index not in selected]
        if not remaining:
            return Decision("等待双杯双饮结算", "两杯都已选中。", "", "")
        action = ("第二杯选" if len(selected) == 1 else "选") + "和".join(remaining)
        reason = "这是按已知信息，最能降低连饮超限风险的组合。"
        if risk:
            reason += "按原酒强估算仍有超限风险。"
        if state.get("doping_active"):
            reason += "兴奋剂仍在生效，每喝一杯触发一份恶魔之肝。"
        reduction = trick.get("pair_reduction_percent")
        if type(reduction) is int and reduction > 0:
            reason += f"本次有 {reduction}% 的概率使醉意增量减半。"
    elif cid in (5, 6):
        is_bell = cid == 5
        if is_bell and selected:
            return Decision("等待错乱之钟结算", "你的杯已选中，接下来由游戏结算。", "", "")
        if assignments and (state.get("standard_rules") is True or state.get("trick_settlement_known") is True):
            chance = trick.get("success_percent")
            probability = Fraction(chance, 100) if type(chance) is int and 0 <= chance <= 100 else None
            ratings = rate_placements(assignments, *inputs.scoring, smash=not is_bell,
                                      bell_success=probability, try_two=is_bell)
            if len(slots) == 3:
                rated = cup_decision("trick", state, ratings, inputs)
                if is_bell:
                    reason = ("已覆盖梵喝一杯或两杯的可能结果。" if probability is None
                              else f"按错乱之钟这轮的 {chance}% 成功率计算。")
                    return replace(rated, explanation=rated.explanation + reason, card="", card_explanation="")
                cup = next(cup for cup in rated.cups if cup.preferred)
                return replace(rated, action=f"打碎{cup.name}", explanation="你跳过饮酒。已比较打碎各杯后梵的可能选择。",
                               card="", card_explanation="")
            target = max(slots, key=lambda index: cup_score(ratings[index]))
        if is_bell:
            reason = "先拿自己能安全喝的一杯，余下的杯由梵选择。"
            if assignments:
                reason += f"当前推荐{CUP_LABELS[target]}。"
            return Decision("选自己的饮用杯", reason, "", "")
        return Decision(f"打碎{CUP_LABELS[target]}", "你跳过本次饮酒。梵从余杯中选酒。", "", "")
    elif cid in (4, 8):
        if cid == 4 and (state.get("standard_rules") is True or state.get("trick_settlement_known") is True):
            multiplier = trick.get("multiplier")
            multiplier = multiplier if type(multiplier) is int and 2 <= multiplier <= 5 else 2
            followups = trick.get("followup_blessings")
            count = 1 + (max(followups, 0) if type(followups) is int else 0)
            locked = state.get("trick_locked_to_first") is True
            plan = blessing_plan(state, inputs, count, multiplier, None if locked else trick.get("followup_bell_rank"),
                                 not locked and trick.get("followup_kiss"), targets=slots, aimed=True)
            if plan:
                steps, explanation = blessing_instructions(plan)
                return Decision(f"强化{CUP_LABELS[plan[1][0]]}", steps + "。" + explanation, "", "")
        if assignments:
            target = max(slots, key=lambda i: sum(cups[i] for cups in assignments))
            if cid == 8 and state.get("fixed_card_drinks") is True:
                target = flip_play(assignments, inputs.scoring, slots)[0]
        if cid == 4:
            action = f"强化{CUP_LABELS[target]}"
            reason = "按已知信息优先强化较烈的一杯。自己拿另一杯，让梵有机会拿到强化杯。"
        else:
            action = f"用「{name}」改变{CUP_LABELS[target]}"
            reason = "优先改变最可能偏烈的一杯，完成抛硬币后再按结果决定喝哪杯。"
    elif cid == 7:
        return advise(state | {"stage": "pick"})
    elif cid == 9 and assignments and state.get("standard_rules") is True:
        ratings = rate_placements(assignments, *inputs.scoring)
        target = max(slots, key=lambda index: cup_score(ratings[index]))
        return Decision(f"选{CUP_LABELS[target]}", "这一杯的醉意可转给梵。", "", "")
    elif trick.get("targetable"):
        action = f"选{CUP_LABELS[target]}作为目标"
        reason = "当前可选目标按中、左、右排序。"
    else:
        action = f"等待{label}结算"
        reason = "用牌完成后，助手会更新选杯建议。"
    return Decision(action, reason, "", "")


def tactical_hints(state, inputs, ratings):
    hand = read_hand(state)
    player, femme = (side_status(state, side) for side in ("player", "femme"))
    preferred = max((ratings[index] for index in CUP_PREFERENCE), key=cup_score) if ratings else None
    assignments = inputs.placements if inputs and preferred else ()
    own_gap = player[1] if player else None
    femme_gap = inputs.finishing_gaps[1] if inputs else femme[1] if femme else None
    blessing = inputs.scoring[6] if inputs else 0
    danger = preferred["loss"] + preferred["draw"] if preferred else None
    safe_win = preferred is not None and preferred["win"] == 1
    wallet = state.get("wallet") or {}
    fee = wallet.get("trick_cost")
    doping_active = state.get("doping_active") is True
    locked = state.get("trick_locked_to_first") is True
    combo_cards = [(slot, card) for slot, card in hand if card.get("usable") is True and not card.get("face_down")]
    blessings = [combo_rank(card) for _, card in combo_cards if card.get("id") == 4]
    bell_rank = next((combo_rank(card) for _, card in combo_cards if card.get("id") == 5), None)
    kiss = any(card.get("id") == 9 for _, card in combo_cards)
    plan = (blessing_plan(state, inputs, len(blessings), blessings[0] + 2, None if locked else bell_rank,
                          not locked and kiss)
            if blessings and not safe_win else None)
    inspect = (check_before_blessing(state, inputs, blessings, bell_rank, kiss, plan[4])
               if plan and not locked and not plan[5] and plan[4] < 1
               and any(card.get("id") == 1 for _, card in combo_cards) else None)
    double_card = next(((slot, card) for slot, card in hand
                        if card.get("id") == 2 and card.get("usable") is True and not card.get("face_down")), None)
    pair_preview = choose_pair(inputs, CUP_PREFERENCE) if assignments and double_card else None
    checked = False
    hints = []
    evaluated = {}
    for slot, card in hand:
        cid = card.get("id")
        label = card_label(slot, card)
        if card.get("face_down"):
            hints.append(CardHint(label, "牌面未揭晓。"))
            continue
        if cid in LIVERS | BAD_BUZZ:
            hints.append(CardHint(label, "被动减轻饮酒醉意。" if cid in LIVERS else "被动增加饮酒醉意。"))
            continue
        if card.get("usable") is not True:
            need = card.get("next_rank_intoxication")
            if type(need) is not int:
                need = card.get("required_intoxication")
            if card.get("sealed"):
                reason = "目前被封印。"
            elif card.get("requires_unopened_glass") and inputs and all(value is not None for value in inputs.known):
                reason = "没有可查验的未开杯。"
            elif player and type(need) is int and not card.get("percentage_requirement") and need > player[0]:
                reason = f"需要 {need} 醉意，目前 {player[0]}。"
            elif type(fee) is int and type(wallet.get("coins")) is int and fee > wallet["coins"]:
                reason = f"金币不足，用牌需要 {fee:,} 金币。"
            else:
                reason = "游戏当前禁止使用，可能受规则或用牌阶段限制。"
            hints.append(CardHint(label, reason))
            continue
        if safe_win:
            reason = ("梵单喝一杯已能达到结算所需醉意。" if cid == 5
                      else "直接选杯已达到本轮最高预计胜率。")
            hints.append(CardHint(label, reason))
            continue
        repeatable = cid not in (1, 10)
        if repeatable and cid in evaluated:
            hints.append(CardHint(label, *evaluated[cid]))
            continue
        priority, action = 0, ""
        reason = "暂时保留。"
        rank = combo_rank(card)
        if cid == 1:
            reason = "查验目前没有可确认的选杯收益。"
            if inspect:
                target, wins = inspect
                priority, action = 116, f"查{CUP_LABELS[target]}，再按揭晓结果安排强化"
                reason = f"先查这一杯，预计能把连招的收尾胜算从 {float(plan[4]):.0%} 提到 {float(wins):.0%}。"
                checked = True
            elif len(assignments) == 1:
                reason = "每杯度数已能确定，建议留牌。"
            elif preferred and not checked:
                checked = True
                target = check_target(inputs, cup_score(preferred), extra_percent=CHECK_EXTRA_CHANCES[rank])
                if target is not None:
                    priority, action = 75, f"查{CUP_LABELS[target]}"
                    reason = "揭晓杯位可以提高本回合的预期选杯评分。"
            elif (not checked and state.get("standard_rules") is True
                  and any(value is None for value in (state.get("known_cups") or (None,)))
                  and not incomplete_glass_decision(state, "cards")):
                checked = True
                priority = 75
                reason = "酒强信息还不足以确认安全杯，先用查验揭晓一杯。"
        elif cid == 2:
            reason = "连喝两杯，先确认醉意空间，并为梵留下高酒精度的那杯。"
            if pair_preview:
                (left, right), risk, wins = pair_preview
                action = f"选{CUP_LABELS[left]}和{CUP_LABELS[right]}"
                comparable = not blessing and state.get("femme_reverse") is not True
                if comparable and risk <= danger and wins > preferred["win"]:
                    priority = 110 if wins == 1 else 88
                    reason = f"连喝这两杯可把本回合胜算从 {float(preferred['win']):.0%} 提到 {float(wins):.0%}。"
                elif comparable and danger >= Fraction(1, 3) and risk < danger:
                    priority = 95
                    reason = f"这两杯组合预计将爆醉风险从 {float(danger):.0%} 降到 {float(risk):.0%}。"
                elif comparable and doping_active and fee == 0 and risk == 0 and wins >= preferred["win"]:
                    priority = 79
                    reason = "兴奋剂已生效，这两杯可以安全连喝，并分别触发恶魔之肝。"
                elif risk >= Fraction(1, 3):
                    reason = f"最稳的组合也有约 {float(risk):.0%} 的爆醉风险，建议留牌。"
                else:
                    reason = f"{action}最稳，但本回合胜算没有提升，建议留牌。"
        elif cid == 3:
            drop, limit_cost = COOL_OFF_VALUES[combo_rank(card)]
            effect = f"醉意 −{drop}，醉意上限 −{limit_cost}。"
            if card.get("effective_rank") is None:
                effect = "按基础效果估算，" + effect
            reason = effect
            after = rescue_card_ratings(inputs, cid, rank) if assignments else None
            if after:
                improved = max(after, key=cup_score)
                risk_after = improved["loss"] + improved["draw"]
                gain = min(player[0], drop) - limit_cost
                if risk_after < danger:
                    priority = 92
                    reason = effect + "可降低这轮直接饮酒的爆醉风险。"
                elif risk_after <= danger and improved["win"] > preferred["win"]:
                    priority = 94
                    reason = effect + "可扩大安全选杯范围，提高本轮胜算。"
                elif risk_after == danger == 0 and gain >= 4 and player[0] + own_gap - preferred["after"] <= 4:
                    priority = 79
                    reason = effect + f"这轮喝完会贴近上限，先用可净增 {gain} 点醉意空间。"
        elif cid == 4:
            reason = "考虑了单次强化、叠加，以及当前可接的收尾牌。"
            if plan:
                action, reason = blessing_instructions(plan)
                priority = 115 if plan[4] == 1 else 99
        elif cid == 5:
            reason = "成功时会让梵喝下另外两杯。"
            if assignments and not blessing and state.get("femme_reverse") is not True:
                success = rate_placements(assignments, *inputs.scoring, try_two=True, bell_success=1)
                chance = Fraction(BELL_CHANCES[combo_rank(card)], 100)
                options = []
                for index in CUP_PREFERENCE:
                    fails, works = ratings[index], success[index]
                    risk = (1 - chance) * (fails["loss"] + fails["draw"]) + chance * (works["loss"] + works["draw"])
                    if risk <= danger and works["win"] > fails["win"]:
                        odds = (1 - chance) * fails["win"] + chance * works["win"]
                        options.append((odds, risk, index))
                best = max(options, key=lambda option: (option[0], -option[1]), default=None)
                if best and best[0] > preferred["win"]:
                    odds, _, target = best
                    priority, action = 96, f"用牌后自己选{CUP_LABELS[target]}"
                    rate_note = "按基础成功率估算" if card.get("effective_rank") is None else "按当前等级计算"
                    reason = (f"钟的成功率 {float(chance):.0%}（{rate_note}），本轮胜率可从"
                              f" {float(preferred['win']):.0%} 提高至 {float(odds):.0%}。")
                else:
                    reason += "当前能安全选的杯位没有额外收尾机会。"
        elif cid == 6:
            reason = "打碎酒杯可避开自己的这次饮酒，优先留给高风险回合。"
            if assignments:
                after = rescue_card_ratings(inputs, cid, rank)
                target = max(CUP_PREFERENCE, key=lambda index: cup_score(after[index]))
                probability = after[target]["loss"] + after[target]["draw"]
                if danger >= Fraction(1, 3) and probability < danger:
                    priority, action = 105, f"打碎{CUP_LABELS[target]}"
                    reason = f"本回合跳过自己的饮酒，预计将爆醉风险从 {float(danger):.0%} 降到 {float(probability):.0%}。"
                elif probability <= danger and after[target]["win"] > preferred["win"]:
                    priority, action = 93, f"打碎{CUP_LABELS[target]}"
                    reason = "跳过自己的饮酒后，能给梵留下更难承受的酒，提高本回合胜算。"
        elif cid == 7:
            reason = "每喝一杯触发一份恶魔之肝。双杯双饮负责开启两杯选择。"
            if doping_active:
                reason = "兴奋剂已生效，保留这张。"
            elif danger == 0 and preferred["after"] > player[0]:
                room = player[0] + own_gap - preferred["after"]
                limit = state.get("hand_limit")
                if any(other.get("id") in LIVERS for _, other in hand):
                    reason = "手里已有恶魔之肝，先留这张牌。"
                elif type(limit) is int and len(hand) > limit:
                    reason = "手牌已超上限，先处理手牌空间。"
                elif type(limit) is int and room <= 10 + rank * 2:
                    priority = 76 if room <= 6 else 57
                    if (pair_preview and fee == 0 and not blessing and state.get("femme_reverse") is not True
                            and pair_preview[1] == 0 and pair_preview[2] >= preferred["win"]):
                        priority = 81
                        action = f"先用兴奋剂，若仍可出牌再用{card_label(*double_card)}"
                        reason = "这组酒有安全的两杯组合，连喝时可分别触发恶魔之肝。"
                    else:
                        reason = "这一杯能安全喝，喝完后的醉意空间偏小。用牌可补充恶魔之肝。"
        elif cid == 8:
            reason = "把一杯变成水或烈酒。结果会变动，有安全杯时先保留。"
            if assignments and state.get("fixed_card_drinks") is True:
                target, risk, wins, progress, _ = flip_play(assignments, inputs.scoring)
                action = f"改变{CUP_LABELS[target]}"
                if risk < danger:
                    priority = 96
                    reason = f"可把爆醉风险从 {float(danger):.0%} 压到约 {float(risk):.0%}。"
                elif risk == danger and wins > preferred["win"]:
                    priority = 86
                    reason = f"可把本回合胜算从 {float(preferred['win']):.0%} 提到约 {float(wins):.0%}。"
                elif risk == danger == 0 and progress - preferred["progress"] >= Fraction(1, 10):
                    priority = 77
                    reason = "变成水时自己喝能降醉，变成烈酒时可以留给梵，两个结果都能调整拿杯。"
                else:
                    reason = f"{action}是较好的目标，但抛硬币收益有限，建议留牌。"
            elif danger == 1 and own_gap is not None:
                priority, action = 50, f"尝试把{CUP_LABELS[CUP_PREFERENCE[0]]}变成水"
                reason = "当前直接喝一定会达到上限。这张牌提供变出水的机会，等结果出来再选。"
        elif cid == 9:
            reason = "把本回合饮酒增加的醉意转给梵，注意用后手牌可能减少。"
            if assignments and not blessing and state.get("femme_reverse") is not True:
                after = rescue_card_ratings(inputs, cid, rank)
                best_index = max(CUP_PREFERENCE, key=lambda index: cup_score(after[index]))
                best_after = after[best_index]
                risk_after = best_after["loss"] + best_after["draw"]
                if (risk_after < danger or (risk_after <= danger and best_after["win"] > preferred["win"])):
                    priority, action = 100, f"用后选{CUP_LABELS[best_index]}"
                    reason = "把本回合的醉意增量转给梵，能改善你当前的爆醉风险或收尾机会。"
        elif cid == 10:
            reason = "随机替换其他酒诡牌。已有保命牌或收尾组件时，保留现有手牌。"
            others = [other for where, other in hand if where != slot and other.get("id") not in LIVERS | BAD_BUZZ]
            if not others:
                reason = "手中没有其他普通酒诡牌可换。"
            elif state.get("reset_hand_used") is True:
                reason = "本轮已换过手牌，先用新手牌判断。"
            elif (preferred and danger == 0 and player and sum(player) - preferred["after"] >= 6
                  and can_refresh_hand(others, player)):
                priority = 63 + 3 * rank
                reason = "当前有安全杯，喝完还留有醉意空间。可换掉这批收益低的牌，换完再判断。"
        else:
            reason = "当前可用，效果待确认。"
        next_threshold = card.get("next_rank_intoxication")
        if type(card.get("effective_rank")) is int:
            bonus = ""
            if cid == 1 and CHECK_EXTRA_CHANCES[rank]:
                bonus = f"有 {CHECK_EXTRA_CHANCES[rank]}% 的概率额外揭晓一杯。"
            elif cid == 2 and PAIR_REDUCTION_CHANCES[rank]:
                bonus = f"有 {PAIR_REDUCTION_CHANCES[rank]}% 的概率减半，本助手按未触发时评估安全。"
            elif cid == 4:
                bonus = f"这张祝福将目标酒度乘以 {rank + 2}。"
            elif cid == 6 and SMASH_CARD_BONUS[rank]:
                bonus = f"下一次抽牌{SMASH_CARD_BONUS[rank]}。"
            elif cid == 7:
                bonus = f"每喝一杯获得一张 −{rank + 1} 醉意的恶魔之肝。"
            elif cid == 8 and rank:
                bonus = f"硬币转速为基础档的 {COIN_SPEED[rank]}%。"
            elif cid == 9:
                bonus = f"下次抽牌时，手牌仅剩 {rank} 张查验。" if rank else "下次抽牌时手牌清空。"
            elif cid == 10 and RESET_CHECK_CHANCES[rank]:
                bonus = f"有 {RESET_CHECK_CHANCES[rank]}% 的概率额外获得一张查验。"
            reason += bonus
            if type(next_threshold) is int:
                reason += f"醉意到 {next_threshold} 可升到下一档。"
        if priority and not can_spend(wallet.get("coins"), fee):
            priority = 0
            reason = (f"用牌需 {fee:,} 金币，会占用局后升级资金。"
                      if type(fee) is int else "出牌费用待读取，建议保留。")
        elif priority and fee > 0:
            if priority < 80:
                priority = 0
                reason = f"用它要花 {fee:,} 金币，本回合的收益有限，建议留牌。"
            else:
                reason += f"当前用牌需 {fee:,} 金币。"
        if repeatable:
            evaluated[cid] = reason, priority, action
        hints.append(CardHint(label, reason, priority, action))
    return tuple(hints)


def partial_match_outcomes(own_raw, opponent_raw, scoring):
    if own_raw is not None and opponent_raw is not None:
        return {drink_outcome_parts(own_raw, opponent_raw, *scoring)[0]}

    gap, other_gap, current, other_current, reverse, overkill, blessing, effects, other_effects = scoring
    redirect = any(kind == "redirect" for kind, _ in effects)
    if own_raw is None:
        transfer = None if redirect else 0
        own_bust = {False} if redirect and gap > blessing else {False, True}
    else:
        own = max(-current, apply_drink_adjustments(own_raw, effects))
        transfer = max(0, own) if redirect else 0
        own -= transfer
        gaps = (gap, gap - blessing) if blessing else (gap,)
        own_bust = {own >= possible_gap for possible_gap in gaps}

    if opponent_raw is None or transfer is None:
        other_bust = {False, True}
    else:
        if reverse and not any(kind == "invert" for kind, _ in other_effects):
            other_effects = (("invert", 0),) + other_effects
        other = max(-other_current, apply_drink_adjustments(opponent_raw, other_effects))
        other_bust = {other + transfer >= other_gap + overkill}
    return {settlement_outcome(own, other) for own in own_bust for other in other_bust}


def partial_cup_decision(state, stage):
    known = state.get("known_cups", [None] * 3)
    if not isinstance(known, list) or len(known) != 3:
        return None
    if any(abv is not None and type(abv) is not int for abv in known):
        return None
    scoring = cup_scoring(state)
    bottles = public_bottle_placements(state, known)
    if not scoring or not bottles:
        return None
    placements = [tuple(abv for _, abv, _ in row) for row in bottles]
    if not any(None in row for row in placements):
        return None

    total = len(placements)
    cups = []
    for index, name in enumerate(CUP_LABELS):
        guaranteed = Counter()
        possible = Counter()
        pessimistic = Counter()
        for row in placements:
            # Each public placement has equal weight. Unconfirmed strengths widen its outcome set.
            outcomes = {outcome for other, amount in enumerate(row) if other != index
                        for outcome in partial_match_outcomes(row[index], amount, scoring)}
            for outcome in outcomes:
                possible[outcome] += 1
                if len(outcomes) == 1:
                    guaranteed[outcome] += 1
            pessimistic[min(outcomes, key=OUTCOME_RANK.__getitem__)] += 1
        bounds = tuple((Fraction(guaranteed[outcome], total), Fraction(possible[outcome], total))
                       for outcome in OUTCOMES)
        strengths = {row[index] for row in placements}
        displayed = tuple(sorted(abv for abv in strengths if abv is not None))
        source = "含动态酒" if None in strengths and displayed else "动态酒强" if not displayed else "推断"
        if known[index] is not None:
            source = "已查"
        cups.append(CupDecision(name, Fraction(0), *(Fraction(pessimistic[outcome], total) for outcome in OUTCOMES),
                                False, displayed, source, bounds))

    safe = [index for index in CUP_PREFERENCE if not (cups[index].bounds[1][1] or cups[index].bounds[2][1])]
    gap, _, current, _, _, _, _, effects, _ = scoring
    redirect = any(kind == "redirect" for kind, _ in effects)

    def worst_gain(cup):
        if cup.strength_source in ("含动态酒", "动态酒强"):
            return 0  # An unconfirmed drink can only be picked here if positive gain is transferred.
        gain = max(apply_drink_adjustments(abv, effects) for abv in cup.strengths)
        return max(-current, min(0, gain) if redirect else gain)

    def safe_cup_score(index):
        return *cups[index].bounds[0], -worst_gain(cups[index])

    preferred = max(safe, key=safe_cup_score, default=None)
    if preferred is not None:
        cups[preferred] = replace(cups[preferred], selection=Fraction(1), preferred=True)
    cups = tuple(cups)
    if preferred is None:
        return Decision("动态酒强待确认", "各杯的区间已考虑未确定的酒强。当前还没有一杯能确认安全。",
                        "", "", cups)
    if stage == "offer":
        return Decision("锁定这组酒", "按目前的公开信息，这组酒有可确认安全的杯。",
                        "暂不出牌", "先锁定酒组。", cups)
    cup = cups[preferred]
    source = "已揭晓" if known[preferred] is not None else "可由公开酒组推断为安全杯"
    return Decision(f"选已知安全的{cup.name}", f"{cup.name}{source}。喝完的醉意最高为 {current + worst_gain(cup)}/{current + gap}。"
                    "胜负区间仍取决于动态酒强与梵的选杯。", "", "", cups)


def incomplete_glass_decision(state, stage):
    if stage not in ("cards", "pick") or state.get("standard_rules") is not True:
        return None
    player = side_status(state, "player")
    revealed = state.get("known_cups")
    if not player or not isinstance(revealed, list) or len(revealed) != len(CUP_LABELS):
        return None
    increase = state.get("player_blessing_drop")
    min_gap = player[1] - (increase if type(increase) is int and increase > 0 else 0)
    effects = drink_adjustments(state.get("player_drink_effects"))
    if effects is None:
        return None
    public = public_bottle_placements(state, revealed)
    redirect = any(kind == "redirect" for kind, _ in effects)
    safe = []
    for index in CUP_PREFERENCE:
        candidates = {row[index][1] for row in public} if public else {revealed[index]}
        if any(type(amount) is not int for amount in candidates):
            continue
        worst = max(apply_drink_adjustments(amount, effects) for amount in candidates)
        if redirect:
            worst = min(0, worst)
        worst = max(-player[0], worst)
        if worst < min_gap:
            safe.append((worst, index))
    if not safe:
        return None
    amount, index = min(safe, key=lambda candidate: candidate[0])
    name = CUP_LABELS[index]
    source = "已揭晓" if revealed[index] is not None else "可由公开酒组推断"
    return Decision(f"选已知安全的{name}", f"{name}{source}。喝完的醉意最高为 {player[0] + amount}/{sum(player)}。"
                    "完整胜率仍有待确认的酒强。", "", "")


def advise(state):
    stage = state.get("stage")
    if stage == "rule":
        return advise_rule(state)
    if stage == "discard":
        return advise_discard(state)
    if stage == "trick":
        return advise_selected_trick(state)
    if stage == "card_result":
        return advise_card_result(state)
    if stage == "reader_error":
        detail = state.get("reader_error")
        reason = "本次游戏状态读取失败，接口会自动重试。"
        if detail:
            reason += f"\n{detail}"
        return Decision("游戏接口读取中断", reason, "", "")
    if stage == "trick_overuse":
        return Decision("醉意上限已耗尽", "游戏正在进入酒诡过量结局。", "", "")
    if stage == "between_matches":
        return Decision("对局已结束", "在酒吧可以查看灵魂价格和局后升级。", "", "")
    if stage == "settling":
        player = state.get("player") or {}
        femme = state.get("femme") or {}
        current, limit = player.get("intoxication"), player.get("limit")
        if player.get("busted") is True:
            action = "双方均已爆醉" if femme.get("busted") is True else "你已爆醉"
            return Decision(action, "游戏已判定爆醉。请查看结算或可用的复活选项。", "", "")
        if femme.get("busted") is True:
            return Decision("梵已爆醉", "等待游戏完成结算。", "", "")
        if type(current) is int and type(limit) is int and current >= limit > 0:
            return Decision("醉意达到上限", f"实际醉意 {current}/{limit}。等待游戏判定。", "", "")
        if state.get("settlement_dialogue"):
            return Decision("结算对话中", "如果游戏显示继续提示，先完成对话。下一轮的酒组出现后会立即给建议。", "", "")
        return Decision("等待本轮结算", "游戏结算完成后会更新建议。", "", "")
    if stage == "dialogue":
        return Decision("游戏对话中", "选酒还未开放，游戏显示选项后会更新建议。", "", "")
    if stage == "preparing_offer":
        return Decision("游戏正在准备酒组", "选酒控件出现后会显示锁定或刷新建议。", "", "")
    if stage not in ("offer", "cards", "pick"):
        return Decision("等待游戏开放操作", "出现规则、选酒、用牌、选杯或弃牌选项后会更新建议。", "", "")

    inputs = cup_inputs(state) if state.get("standard_rules") is True else None
    ratings = rate_placements(inputs.placements, *inputs.scoring) if inputs else None
    if ratings:
        decision = cup_decision(stage, state, ratings, inputs)
    elif state.get("unresolved_glass_change") is True:
        decision = incomplete_glass_decision(state, stage) or Decision(
            "先确认改酒结果", "起始酒组仍可查看。优先揭晓一杯，确认当前有安全杯后再选。", "", "")
    elif state.get("standard_rules") is not True:
        reason = SETTLEMENT_BLOCKS.get(state.get("settlement_block"), "部分结算条件尚未确认。")
        decision = Decision("暂不能判断如何选杯", reason, "", "")
    elif state.get("unresolved_dynamic_drink") is True:
        decision = partial_cup_decision(state, stage) or incomplete_glass_decision(state, stage) or Decision(
            "动态酒强待确认", "这组酒含有度数尚未确认的酒。确认后会更新选杯概率。", "", "")
    else:
        decision = Decision("等待完整酒组", "需要双方醉意、上限和本轮公开酒强。", "", "")
    if stage != "cards":
        return decision

    hints = tactical_hints(state, inputs, ratings)
    recommended = max(hints, key=lambda hint: hint.priority, default=None)
    if recommended and recommended.priority:
        action = f"先用{recommended.label}"
        details = recommended.reason
        if recommended.action:
            details = f"{recommended.action}。{details}"
        return replace(decision, action=action, explanation=details, card="建议用牌", card_explanation="", hints=hints)
    if not ratings:
        if decision.action.startswith("选已知安全的"):
            return replace(decision, card="可先选已确认的杯", card_explanation="", hints=hints)
        return replace(decision, card="用牌收益待确认", card_explanation="", hints=hints)
    has_usable = any(
        card.get("usable") is True and card.get("id") not in LIVERS | BAD_BUZZ
        for _, card in read_hand(state)
    )
    if decision.cups and any(cup.preferred and cup.win == 1 for cup in decision.cups):
        reason = "直接选杯已是本轮最高预计胜率。"
    elif has_usable:
        reason = "直接选杯是当前更稳的打法。"
    else:
        reason = "当前没有可用的主动牌。"
    wallet = state.get("wallet") or {}
    fee = wallet.get("trick_cost")
    if type(fee) is int and fee > 0 and not can_spend(wallet.get("coins"), fee):
        reason = f"出牌需 {fee:,} 金币，保留局后升级资金。"
    return replace(decision, card="不用牌", card_explanation=reason, hints=hints)
