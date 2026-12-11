from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Rule:
    key: str
    names: tuple[str, ...]
    effect: str
    severity: int


# Base priorities adapted from RainsOver's PukeyOverlay. See THIRD_PARTY_NOTICES.txt.
RULES = (
    Rule("double", ("双倍", "Double"), "酒精度与金币收支翻倍，梵诡进度也加快。", 85),
    Rule("triple", ("三倍", "Triple"), "酒精度与金币收支变为三倍，下回合又会触发梵诡。", 95),
    Rule("water", ("酒后水", "水追", "Water Chaser"), "酒单可出现能降低醉意的水，默认 −3 度。", 10),
    Rule("hell", ("地狱生命之水", "地狱烈酒", "Hellspirytus"), "酒单可出现通常为 9 度的烈酒。", 75),
    Rule("asta", ("阿斯塔龙舌兰", "阿斯塔奎拉", "Astaquila", "Astarquila"),
         "梵的醉意减半，酒单加入以她减半后醉意为基准的酒。", 65),
    Rule("chaos", ("混沌诡计", "混乱把戏", "Chaos Trick"), "随机替换普通手牌，保留恶魔之肝与烂醉。", 60),
    Rule("sudden", ("殊死一搏", "突然死亡", "骤死", "Sudden Death"), "酒单只出现 5 度及以上的酒。", 75),
    Rule("fog", ("脑雾", "Brain Fog"), "用牌所需醉意提高 20 点。", 80),
    Rule("armageddon", ("末日决战", "末日", "Armageddon"), "酒单只有水与地狱生命之水。", 85),
    Rule("limit", ("限制", "Limit"), "本回合只允许使用一种随机酒诡卡。", 80),
    Rule("decree", ("恶魔谕令", "恶魔法令", "恶魔敕令", "Demon's Decree"), "梵喝酒时按酒精度减少醉意。", 95),
    Rule("last_call", ("终杯宣告", "最后召唤", "最后通牒", "Last Call"),
         "需要让梵超醉才能赢，普通爆醉会让她回到上限减 6。", 70),
    Rule("hangover", ("宿醉", "Hangover"), "一张随机手牌变成会增加饮酒醉意的「烂醉」。", 55),
    Rule("femme_blessing", ("梵的祝福", "梵之祝福", "Femme's Blessing"),
         "除非你喝的酒比梵更烈，否则你的醉意上限扣 10。", 60),
    Rule("tax", ("诡计税", "酒诡税", "Trick Tax"), "每次出牌会额外花费金币。", 45),
)


def normalize(name):
    return re.sub(r"[\W_]+", "", name.casefold()) if isinstance(name, str) else ""


RULE_BY_NAME = {normalize(name): rule for rule in RULES for name in rule.names}
RULE_BY_ID = {1: RULES[0], 2: RULES[1], 9: RULES[7]}


def find_rule(offer):
    return RULE_BY_NAME.get(normalize(offer.get("name"))) or RULE_BY_ID.get(offer.get("id"))


# Check is worth more when the glass positions are still hidden. The two
# passive families also have opposite effects on the player's next drinks.
KEEP_VALUE = {
    1: 52, 2: 50, 3: 85, 4: 70, 5: 72, 6: 92, 7: 45, 8: 58, 9: 95, 10: 65,
    101: 83, 102: 86, 103: 89, 104: 92,
    201: 5, 202: 4, 203: 3, 204: 2,
}
LIVERS = frozenset(range(101, 105))
BAD_BUZZ = frozenset(range(201, 205))
TRICK_NAMES = {
    1: "查验", 2: "双杯双饮", 3: "冷静", 4: "恶魔的祝福", 5: "错乱之钟",
    6: "碎杯破局", 7: "兴奋剂", 8: "天堂地狱", 9: "呕吐之吻", 10: "重置一饮",
}
DRINK_TRICKS = (
    (8, ("路西法", "Lucifer", "Lucifabsinthe")),
    (5, ("贝尔芬格", "Belphegor", "Belphemead")),
    (9, ("阿斯莫德", "Asmodeus", "Asmoretto")),
    (4, ("玛门", "Mammon", "Mammotreau")),
    (6, ("撒旦", "Satan", "Satavodka")),
    (10, ("利维坦", "Leviathan", "Leviavit")),
    (7, ("别西卜", "Beelzebub", "Beelzebourbon")),
)


def drink_reward_id(drink):
    if "reward_card_id" in drink:
        card_id = drink["reward_card_id"]
        return card_id if type(card_id) is int and card_id in TRICK_NAMES else None
    name = drink.get("name")
    if isinstance(name, str):
        name = name.casefold()
        for card_id, aliases in DRINK_TRICKS:
            if any(alias.casefold() in name for alias in aliases):
                return card_id


def card_value(card):
    if card.get("face_down"):
        return 57
    return KEEP_VALUE.get(card.get("id"), 50)
