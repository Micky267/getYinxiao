#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把音效文件名里的英文改成中文（整段短语翻译优先，失败再逐词兜底）。

用法（在 getYinxiao 目录下执行）：

    python tools/zh_rename.py                  # 演练：只生成对照表，不动任何文件
    python tools/zh_rename.py --limit 30       # 先看 30 条样本
    python tools/zh_rename.py --apply          # 真正复制到 sfx_zh/ 并写对照表
    python tools/zh_rename.py --apply --offline    # 只用内置词表，不联网
    python tools/zh_rename.py --email you@x.com    # 提高 MyMemory 每日额度

设计要点：
1. 只读 sfx_new，产出写到 sfx_zh（原文件不动，随时可重跑）。
2. 文件名切成三部分：英文 slug / _freesound-<uuid8> / .mp3，uuid 必须保留（溯源用）。
3. 先清洗：去掉格式后缀、录音编号、无意义词；再**整段短语**丢给翻译接口（比逐词准得多，
   例如 wind chimes→风铃、room tone→环境音、call center→客服中心）。
4. 短语翻译失败时退化为逐词（内置词表 → 缓存 → 接口），保证脚本永远能跑完。
5. 同一个短语只查一次，结果缓存在 tools/zh_cache.json，重跑不重复消耗额度。
6. 翻译不理想的条目标 status=partial，并汇总到 zh_todo.csv 方便人工补。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # getYinxiao/
DEFAULT_SRC = ROOT / "sfx_new"
DEFAULT_OUT = ROOT / "sfx_zh"
DEFAULT_REPORT = ROOT / "tools" / "zh_reports"
DEFAULT_CACHE = ROOT / "tools" / "zh_cache.json"
MANIFEST = ROOT / "sfx_old" / "manifest.jsonl"

# 名字形如: <slug>_freesound-<uuid>_.mp3 （也兼容没有结尾下划线的旧格式）
NAME_RE = re.compile(
    r"^(?P<slug>.+?)_freesound-(?P<uid>[0-9a-fA-F]{8})[0-9a-fA-F-]*(?:_)?\.(?P<ext>mp3)$",
    re.IGNORECASE,
)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
ASCII_WORD_RE = re.compile(r"[A-Za-z]")


# ---------------------------------------------------------------- 内置词表
# 音效领域高频词。命中这些就不用联网，且术语更统一。想改直接改这里。
DICT = {
    # 动物
    "dog": "狗", "dogs": "狗", "puppy": "小狗", "puppies": "小狗", "cat": "猫",
    "kitten": "小猫", "bark": "叫声", "barking": "叫声", "barks": "叫声",
    "growl": "低吼", "growling": "低吼", "howl": "嚎叫", "howling": "嚎叫",
    "meow": "喵叫", "purr": "呼噜声", "roar": "咆哮", "roaring": "咆哮",
    "tiger": "老虎", "lion": "狮子", "bear": "熊", "wolf": "狼", "fox": "狐狸",
    "horse": "马", "neigh": "嘶鸣", "cow": "牛", "moo": "哞哞", "pig": "猪",
    "sheep": "羊", "goat": "山羊", "duck": "鸭子", "quack": "嘎嘎",
    "chicken": "鸡", "rooster": "公鸡", "crow": "啼叫", "bird": "鸟",
    "birds": "鸟", "chirp": "鸣叫", "chirping": "鸣叫", "owl": "猫头鹰",
    "eagle": "老鹰", "hawk": "鹰", "seagull": "海鸥", "penguin": "企鹅",
    "whale": "鲸鱼", "dolphin": "海豚", "seal": "海豹", "frog": "青蛙",
    "croak": "蛙鸣", "cricket": "蟋蟀", "bee": "蜜蜂", "buzz": "嗡嗡",
    "snake": "蛇", "hiss": "嘶嘶声", "elephant": "大象", "trumpet": "象鸣",
    "monkey": "猴子", "dinosaur": "恐龙", "dragon": "龙", "bat": "蝙蝠",
    "mouse": "老鼠", "rat": "老鼠", "squeak": "吱吱声", "insect": "昆虫",
    "animal": "动物", "animals": "动物", "wildlife": "野生动物",
    "zoo": "动物园", "farm": "农场",
    # 人声
    "human": "人声", "people": "人群", "man": "男人", "woman": "女人",
    "child": "小孩", "children": "小孩", "kid": "小孩", "baby": "婴儿",
    "laugh": "笑声", "laughing": "笑声", "cry": "哭声", "crying": "哭声",
    "scream": "尖叫", "shout": "喊叫", "whisper": "低语", "sigh": "叹气",
    "yawn": "哈欠", "cough": "咳嗽", "sneeze": "打喷嚏", "breath": "呼吸",
    "breathing": "呼吸声", "snore": "打鼾", "snoring": "打鼾", "gasp": "喘气",
    "voice": "人声", "talking": "说话", "speech": "说话声", "crowd": "人群",
    "applause": "掌声", "clap": "拍手", "clapping": "拍手声",
    "footsteps": "脚步声", "footstep": "脚步声", "steps": "脚步",
    # 交通
    "car": "汽车", "cars": "汽车", "truck": "卡车", "bus": "公交车",
    "motorcycle": "摩托车", "bike": "自行车", "bicycle": "自行车",
    "train": "火车", "subway": "地铁", "plane": "飞机", "airplane": "飞机",
    "aircraft": "飞机", "helicopter": "直升机", "boat": "船", "ship": "轮船",
    "engine": "引擎", "horn": "喇叭", "siren": "警笛", "traffic": "交通",
    "road": "道路", "highway": "公路", "city": "城市", "street": "街道",
    "passing": "驶过", "drive": "行驶", "driving": "行驶", "brake": "刹车",
    "tire": "轮胎", "railway": "铁路", "station": "车站",
    # 生活 / 物品
    "door": "门", "doors": "门", "knock": "敲门", "knocking": "敲门声",
    "window": "窗户", "glass": "玻璃", "water": "水", "pour": "倒水",
    "pouring": "倒水", "drip": "滴水", "dripping": "滴水声",
    "splash": "水花", "boil": "煮沸", "boiling": "沸腾", "kettle": "水壶",
    "pot": "锅", "pan": "平底锅", "dish": "餐具", "plate": "盘子",
    "cup": "杯子", "cutlery": "餐具", "coin": "硬币", "coins": "硬币",
    "money": "钱", "paper": "纸", "book": "书", "page": "书页", "pen": "笔",
    "keyboard": "键盘", "typing": "打字", "click": "点击",
    "clicking": "点击声", "phone": "手机", "ringtone": "铃声", "ring": "响铃",
    "bell": "铃", "alarm": "警报", "clock": "钟", "tick": "滴答",
    "ticking": "滴答声", "switch": "开关", "button": "按钮", "light": "灯",
    "zipper": "拉链", "bag": "包", "box": "箱子", "plastic": "塑料",
    "metal": "金属", "wood": "木头", "wooden": "木制", "stone": "石头",
    "sand": "沙子", "fire": "火", "flame": "火焰", "burning": "燃烧",
    "match": "火柴", "candle": "蜡烛", "smoke": "烟", "wind": "风",
    "rain": "雨", "thunder": "雷", "storm": "暴风雨", "snow": "雪",
    "ocean": "海洋", "sea": "海", "waves": "海浪", "river": "河流",
    "lake": "湖", "stream": "溪流", "forest": "森林", "jungle": "丛林",
    "cave": "洞穴", "desert": "沙漠", "village": "村庄", "night": "夜晚",
    "morning": "早晨", "day": "白天", "atmosphere": "氛围",
    "ambience": "环境音", "ambient": "环境音", "room": "房间",
    "house": "房子", "home": "家里", "kitchen": "厨房", "bathroom": "浴室",
    "office": "办公室", "school": "学校", "market": "市场",
    "restaurant": "餐厅", "bar": "酒吧", "crowded": "嘈杂",
    "quiet": "安静", "loud": "响亮", "soft": "轻柔", "heavy": "沉重",
    "creaking": "吱呀声", "creak": "吱呀声", "rustle": "沙沙声",
    "scratch": "刮擦", "scratching": "刮擦声", "impact": "撞击",
    "hit": "打击", "bump": "碰撞", "crash": "撞击声", "smash": "破碎",
    "break": "破碎", "shatter": "碎裂", "explosion": "爆炸",
    "gunshot": "枪声", "shot": "枪声", "whoosh": "嗖声", "swoosh": "嗖声",
    "swish": "挥动", "woosh": "风声", "machine": "机器", "robot": "机器人",
    "vacuum": "吸尘器", "fan": "风扇", "drill": "电钻", "hammer": "锤子",
    "saw": "锯", "chainsaw": "电锯", "lawnmower": "割草机",
    "printer": "打印机", "camera": "相机", "shutter": "快门",
    "tape": "磁带", "vinyl": "黑胶", "radio": "收音机", "tv": "电视",
    "game": "游戏", "arcade": "街机",
    # 抽象 / 音乐
    "sound": "声音", "sounds": "声音", "noise": "噪音", "effect": "音效",
    "effects": "音效", "sample": "采样", "loop": "循环", "beat": "节拍",
    "music": "音乐", "instrument": "乐器", "drum": "鼓", "guitar": "吉他",
    "piano": "钢琴", "violin": "小提琴", "flute": "长笛",
    "saxophone": "萨克斯", "whistle": "口哨", "chime": "风铃",
    "chimes": "风铃", "gong": "锣", "cymbal": "镲", "bass": "低音",
    "melody": "旋律", "tone": "音调", "note": "音符", "pitch": "音高",
    "echo": "回声", "reverb": "混响", "silence": "静音",
    "static": "静电声", "hum": "嗡鸣", "beep": "哔声", "ding": "叮",
    "dong": "咚", "pop": "爆音", "crackle": "噼啪", "crackling": "噼啪",
    "fizz": "嘶嘶", "bubble": "气泡", "squish": "挤压", "squishy": "湿软",
    # 动作 / 修饰
    "single": "单声", "double": "双声", "short": "短", "long": "长",
    "fast": "快速", "slow": "缓慢", "deep": "低沉", "high": "高",
    "low": "低", "big": "大", "small": "小", "little": "小",
    "tiny": "微小", "angry": "愤怒", "happy": "欢快", "sad": "悲伤",
    "scary": "恐怖", "creepy": "诡异", "funny": "滑稽",
    "cartoon": "卡通", "realistic": "写实", "close": "近距",
    "distant": "远处", "far": "远", "inside": "室内", "outside": "室外",
    "indoor": "室内", "outdoor": "室外", "wet": "湿", "dry": "干",
    "warm": "温暖", "cold": "寒冷", "electric": "电子",
    "mechanical": "机械", "digital": "数字", "natural": "自然",
    "artificial": "人造", "synthetic": "合成", "original": "原声",
    "variation": "变体", "version": "版本", "take": "版本", "part": "部分",
    "busy": "繁忙", "medium": "中", "minute": "分钟", "minutes": "分钟",
    "second": "秒", "seconds": "秒", "hour": "小时", "loopable": "可循环",
    "breeze": "微风", "gentle": "轻柔", "mediums": "中",
}

# 第二批词表（按实际语料里出现频次补的，见 tools/zh_reports 里统计）
DICT.update({
    "closing": "关闭", "closed": "关闭", "start": "开始", "starting": "开始",
    "keys": "钥匙", "key": "钥匙", "skateboard": "滑板", "skate": "滑板",
    "monster": "怪物", "jingling": "叮当", "jingle": "叮当",
    "left": "左", "right": "右", "toilet": "马桶", "police": "警察",
    "open": "打开", "opening": "打开", "pass": "经过", "passes": "经过",
    "passing": "经过", "grunt": "咕哝", "gravel": "砾石", "male": "男声",
    "flush": "冲水", "flushing": "冲水", "ambulance": "救护车",
    "crickets": "蟋蟀", "park": "公园", "running": "跑步", "run": "跑",
    "bleats": "咩叫", "bleating": "咩叫", "baa": "咩", "swallow": "吞咽",
    "faucet": "水龙头", "tap": "水龙头", "stop": "停止", "ringing": "铃声",
    "call": "叫声", "calls": "叫声", "crows": "乌鸦", "alien": "外星",
    "cheering": "欢呼", "female": "女声", "clink": "叮当",
    "washing": "洗涤", "hard": "坚硬", "rev": "油门", "croaking": "蛙鸣",
    "coughing": "咳嗽", "chair": "椅子", "clucking": "咯咯",
    "scratchin": "刮擦", "koala": "考拉", "panda": "熊猫",
    "jaguar": "美洲豹", "times": "次", "donkey": "驴", "hippo": "河马",
    "squirrel": "松鼠", "sliding": "滑动", "concrete": "混凝土",
    "large": "大", "flyover": "高架", "llama": "美洲驼",
    "quacking": "嘎嘎", "alligator": "鳄鱼", "deer": "鹿", "toy": "玩具",
    "rhino": "犀牛", "braying": "驴叫", "frogs": "青蛙", "turkey": "火鸡",
    "gobble": "火鸡叫", "knight": "骑士", "chainmail": "锁子甲",
    "yawning": "哈欠", "scrape": "刮擦", "dishes": "餐具",
    "rustling": "沙沙", "cleaner": "清洁工", "honk": "喇叭",
    "playing": "玩耍", "air": "空气", "very": "非常", "distance": "远处",
    "reverb2": "混响", "bees": "蜜蜂", "cow": "牛", "cows": "牛",
    "geese": "鹅", "goose": "鹅", "seagulls": "海鸥", "gull": "海鸥",
    "ducks": "鸭子", "hens": "母鸡", "hen": "母鸡", "chick": "小鸡",
    "lamb": "小羊", "lambs": "小羊", "pony": "小马", "camel": "骆驼",
    "ostrich": "鸵鸟", "peacock": "孔雀", "parrot": "鹦鹉",
    "flamingo": "火烈鸟", "pelican": "鹈鹕", "swan": "天鹅",
    "gorilla": "大猩猩", "chimpanzee": "黑猩猩", "baboon": "狒狒",
    "leopard": "豹", "cheetah": "猎豹", "hyena": "鬣狗",
    "kangaroo": "袋鼠", "zebra": "斑马", "giraffe": "长颈鹿",
    "walrus": "海象", "orca": "虎鲸", "pterodactyl": "翼龙",
    "t-rex": "霸王龙", "trex": "霸王龙", "raptor": "迅猛龙",
    "baby": "幼崽", "cub": "幼崽", "pup": "幼崽", "kitten": "小猫",
    "puppy": "小狗", "calves": "小牛", "piglet": "小猪",
    "bellow": "低沉吼叫", "bellows": "低沉吼叫", "chirps": "鸣叫",
    "caw": "鸦叫", "caws": "鸦叫", "hoot": "猫头鹰叫",
    "screech": "尖叫", "trill": "颤鸣", "warble": "啭鸣",
    "growls": "低吼", "snarl": "咆哮", "whine": "哀鸣",
    "pant": "喘气", "panting": "喘气", "sniff": "嗅", "sniffing": "嗅",
    "chew": "咀嚼", "chewing": "咀嚼", "gulp": "吞咽", "slurp": "吸溜",
    "sip": "啜饮", "drink": "喝", "drinking": "喝", "eating": "吃",
    "bite": "咬", "lick": "舔", "gargle": "漱口", "spit": "吐",
    "kiss": "亲吻", "lips": "嘴唇", "teeth": "牙齿", "tongue": "舌头",
    "throat": "喉咙", "nasal": "鼻音", "giggle": "咯咯笑",
    "giggling": "咯咯笑", "chuckle": "轻笑", "sob": "抽泣",
    "sobbing": "抽泣", "groan": "呻吟", "moan": "呻吟",
    "screaming": "尖叫", "yell": "大喊", "yelling": "大喊",
    "murmur": "低语", "mumbling": "嘟囔", "chant": "吟唱",
    "singing": "唱歌", "song": "歌", "humming": "哼唱",
    "gasping": "喘气", "wheezing": "喘息", "snorting": "喷鼻息",
    "hiccup": "打嗝", "burp": "打嗝", "blowing": "吹气",
    "sneeze2": "喷嚏", "spray": "喷洒", "squirt": "喷射",
    "stomp": "跺脚", "stomping": "跺脚", "jump": "跳", "landing": "落地",
    "climb": "攀爬", "walk": "走路", "walking2": "走路",
    "crawl": "爬行", "swim": "游泳", "splash2": "水花",
})

# 第三批：语料里剩下的高频词
DICT.update({
    "buzzing": "嗡嗡", "away": "远处", "meowing": "喵叫", "roars": "咆哮",
    "steam": "蒸汽", "cheer": "欢呼", "whistling": "口哨声",
    "slide": "滑动", "floor": "地板", "clinking": "叮当", "into": "进入",
    "wine": "葡萄酒", "jet": "喷气机", "mountain": "山",
    "cafeteria": "自助餐厅", "kids": "小孩", "moderate": "中等",
    "moving": "移动", "noisy": "嘈杂", "near": "近处", "good": "良好",
    "trees": "树木", "hissing": "嘶嘶", "fly": "飞", "bison": "野牛",
    "imitation": "模仿", "type": "类型", "three": "三",
    "creature": "生物", "globe": "地球", "pack": "群", "twice": "两次",
    "chatter": "叽喳", "underwater": "水下", "bleat": "咩叫",
    "group": "群", "oiseaux": "鸟", "hooves": "蹄声", "muddy": "泥泞",
    "surface": "水面", "layer": "层", "turning": "转动",
    "otters": "水獭", "hooting": "猫头鹰叫", "squeal": "尖叫声",
    "me": "我", "red": "红", "rex": "霸王龙", "aggressive": "凶猛",
    "zombie": "僵尸", "young": "幼年", "evil": "邪恶",
    "sneezing": "打喷嚏", "then": "然后", "turn": "转动",
    "fizzy": "气泡", "sink": "水槽", "tea": "茶", "over": "越过",
    "pull": "拉", "sirens": "警笛", "listener": "听众",
    "chevrolet": "雪佛兰", "lacetti": "拉塞蒂", "rimbis": "林比斯",
    "fiat": "菲亚特", "berlingamescene": "柏林游戏场景",
    "san": "圣", "antonio": "安东尼奥", "alaska": "阿拉斯加",
    "harbor": "港口", "harbour": "港口", "beach": "海滩",
    "canyon": "峡谷", "plateau": "高原", "swamp": "沼泽",
    "marsh": "沼泽", "meadow": "草地", "garden": "花园",
    "playground": "操场", "pool": "泳池", "gym": "健身房",
    "church": "教堂", "temple": "寺庙", "library": "图书馆",
    "museum": "博物馆", "airport": "机场", "harbor2": "港口",
    "crossing": "十字路口", "intersection": "十字路口",
    "sidewalk": "人行道", "bridge": "桥", "tunnel": "隧道",
    "elevator": "电梯", "escalator": "扶梯", "stairs": "楼梯",
    "roof": "屋顶", "basement": "地下室", "garage": "车库",
    "hallway": "走廊", "corridor": "走廊", "lobby": "大厅",
    "classroom": "教室", "office2": "办公室", "elevator2": "电梯",
})

# 更像编号/参数、没有语义的词，见 NOISE.update（定义在 NOISE 之后）

# 这些词对最终名字没有信息量，直接丢掉
NOISE = {
    "sfx", "fx", "hq", "preview", "field", "recording", "recordings",
    "recorded", "audio", "wav", "wave", "mp3", "ogg", "flac", "aif", "aiff",
    "m4a", "wma", "128kbps", "320kbps", "mono", "stereo", "hd", "highquality",
    "free", "copyright", "creativecommons", "cc0", "cc", "by", "the", "a",
    "an", "of", "and", "in", "on", "at", "to", "with", "for", "from",
    "vol", "volume", "no", "number", "part", "amb", "lb", "tm", "tmc", "sw",
    "vds", "ms", "rm", "st", "alt", "alt2", "v1", "v2", "v3", "raw", "mix",
    "master", "final", "test", "demo", "copy", "new", "old", "loopable2",
}

# 更像编号/参数、没有语义的词，也丢掉
NOISE.update({
    "96khz", "48khz", "44khz", "24bit", "16bit", "92bpm", "bpm", "khz",
    "qld", "skqql", "rbh", "int", "ext", "w", "s", "or", "like", "off",
    "up", "down", "out", "x", "y", "z",
})

# 形如 1–4 位十六进制的短串，多半是录音编号
CODE_LIKE = re.compile(r"^[0-9a-f]{1,4}$")
DIGITS = re.compile(r"^\d+$")


def log(msg: str) -> None:
    print(msg, flush=True)


def setup_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass


def tidy(zh: str) -> str:
    """去掉中文之间的空格、收拢空白、去掉标点。"""
    zh = zh.replace("\u3000", " ")
    # 文件名里不放标点（全角冒号、顿号之类容易在界面上显得脏）
    zh = re.sub(r"[，。、！？：；·—…“”‘’（）()\"']", "", zh)
    zh = re.sub(r"\s+", " ", zh).strip()
    # 中文之间不留空格
    zh = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", zh)
    # 中文与英文/数字之间也不留空格（"Rimbis 小号 7" → "Rimbis小号7"）
    zh = re.sub(r"(?<=[\u4e00-\u9fff])\s+", "", zh)
    zh = re.sub(r"\s+(?=[\u4e00-\u9fff])", "", zh)
    zh = zh.strip(" -_")
    return zh


def prune(tokens: list[str]) -> list[str]:
    """相邻两个词意思重复时（如 breeze / wind → 微风 / 风），只留信息量大的那个。"""
    out: list[str] = []
    for t in tokens:
        low = t.lower()
        if out and low in DICT and out[-1] in DICT:
            prev = DICT[out[-1]]
            cur = DICT[low]
            if cur and cur in prev and len(cur) < len(prev):
                continue                      # 后一个被前一个包含了，丢掉后一个
            if prev and prev in cur and len(prev) < len(cur):
                out[-1] = low                 # 前一个被后一个包含了，换成后一个
                continue
        out.append(t)
    return out


def shorten(name: str, limit: int = 28) -> str:
    """名字太长在界面上不好看，截到 limit 个字符以内。"""
    if len(name) <= limit:
        return name
    cut = name[:limit]
    cut = re.split(r"[ _-]", cut)[0] if " " in cut or "_" in cut else cut
    return cut.strip(" -_")


class Translator:
    """缓存 + MyMemory 免费接口。短语与单词共用一个缓存。"""

    API = "https://api.mymemory.translated.net/get"

    def __init__(self, cache_path: Path, sleep: float, offline: bool,
                 email: str = "") -> None:
        self.cache_path = cache_path
        self.sleep = sleep
        self.offline = offline
        self.email = email
        self.cache: dict[str, str] = {}
        self.hits = 0
        self.queries = 0
        self.failures = 0
        self.paused = False
        if cache_path.exists():
            try:
                self.cache = json.loads(cache_path.read_text(encoding="utf-8"))
            except Exception:
                self.cache = {}

    def save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(
            json.dumps(self.cache, ensure_ascii=False, indent=0, sort_keys=True),
            encoding="utf-8",
        )

    def _query(self, text: str) -> str:
        if self.paused:
            return ""
        params = {"q": text, "langpair": "en|zh-CN"}
        if self.email:
            params["de"] = self.email
        url = self.API + "?" + urllib.parse.urlencode(params)
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            self.failures += 1
            log(f"    [warn] 翻译请求失败: {type(exc).__name__}")
            return ""
        body = (data.get("responseData") or {}).get("translatedText") or ""
        body = body.strip()
        quote_map = {"&#39;": "'", "&quot;": '"', "&amp;": "&"}
        for k, v in quote_map.items():
            body = body.replace(k, v)
        if body.upper().startswith("MYMEMORY WARNING"):
            log("    [warn] MyMemory 今日额度用尽，后续只用缓存与内置词表")
            self.paused = True
            return ""
        self.queries += 1
        time.sleep(self.sleep)
        return body

    def phrase(self, text: str) -> str:
        """整段翻译；失败或翻不出来返回空串。"""
        key = "p:" + text.lower()
        if key in self.cache:
            self.hits += 1
            return self.cache[key]
        if self.offline:
            return ""
        body = self._query(text)
        if not body or not CJK_RE.search(body):
            return ""
        body = tidy(body)
        self.cache[key] = body
        return body

    def word(self, w: str) -> tuple[str, str]:
        """返回 (中文, 状态)，状态 dict/cache/api/keep。"""
        low = w.lower()
        if low in DICT:
            self.hits += 1
            return DICT[low], "dict"
        key = "w:" + low
        if key in self.cache:
            self.hits += 1
            return self.cache[key], "cache"
        if self.offline or not ASCII_WORD_RE.search(low):
            return w, "keep"
        body = self._query(low)
        if not body or not CJK_RE.search(body) or body.lower() == low:
            return w, "keep"
        body = tidy(body)
        self.cache[key] = body
        return body, "api"


def parse_name(path: Path) -> tuple[str, str] | None:
    m = NAME_RE.match(path.name)
    if not m:
        return None
    return m.group("slug"), m.group("uid").lower()


def clean_tokens(slug: str) -> tuple[list[str], bool]:
    """清洗 slug，返回 (保留的词, 是否像编号串)。"""
    raw = [t for t in re.split(r"[-_\s]+", slug) if t]
    tokens: list[str] = []
    code_like = 0
    for i, t in enumerate(raw):
        low = t.lower()
        if low in NOISE:
            continue
        if DIGITS.match(low):
            # ≥3 位数字（年份/目录号）当场次丢弃；1–2 位保留（"1 minute rain" 的 1）
            if len(low) >= 3:
                code_like += 1
            else:
                tokens.append(low)
            continue
        if CODE_LIKE.match(low) and low not in DICT and any(ch.isdigit() for ch in low):
            # 纯十六进制且带数字的片段（如 a3f2、f7）才算编号；cafe/face 这类真词不能丢
            code_like += 1
            continue
        tokens.append(low)
    return tokens, code_like >= 2


def all_in_dict(tokens: list[str]) -> bool:
    return all((t.lower() in DICT) for t in tokens if ASCII_WORD_RE.search(t))


def compose_wordwise(tokens: list[str], tr: Translator) -> tuple[str, str, list[str]]:
    parts: list[str] = []
    status = "ok"
    unknown: list[str] = []
    for tok in tokens:
        if not ASCII_WORD_RE.search(tok):
            parts.append(tok)
            continue
        zh, st = tr.word(tok)
        if st == "keep":
            status = "partial"
            unknown.append(tok)
        parts.append(zh)
    return "".join(parts), status, unknown


def compose(tokens: list[str], tr: Translator) -> tuple[str, str, list[str]]:
    """先查大模型预翻译结果，其次整段短语，最后逐词。"""
    tokens = prune(tokens)
    if not tokens:
        return "", "empty", []
    ascii_tokens = [t for t in tokens if ASCII_WORD_RE.search(t)]

    phrase = " ".join(tokens)
    hit = tr.cache.get("l:" + phrase.lower())
    if hit:
        leftover = ASCII_WORD_RE.findall(hit)
        return tidy(hit), ("ok" if len(leftover) <= 2 else "partial"), []

    if len(ascii_tokens) >= 2 and not all_in_dict(tokens):
        zh = tr.phrase(phrase)
        if zh:
            leftover = ASCII_WORD_RE.findall(zh)
            status = "ok" if len(leftover) <= 2 else "partial"
            return tidy(zh), status, []

    zh, status, unknown = compose_wordwise(tokens, tr)
    return tidy(zh), status, unknown


def load_manifest() -> dict[str, dict]:
    idx: dict[str, dict] = {}
    if not MANIFEST.exists():
        return idx
    with MANIFEST.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            uid = str(r.get("id", ""))[:8].lower()
            if uid:
                idx[uid] = r
    return idx


def safe_name(text: str) -> str:
    text = re.sub(r'[\\/:*?"<>|]', "", text)
    return text.strip().strip(".")


# ---------------------------------------------------------------- 大模型翻译
LLM_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
ENGINE_LABEL = {
    "llm": "阿里云百炼大模型（整句意译）",
    "mymemory": "短语翻译 + 逐词兜底（MyMemory）",
    "dict": "仅内置词表",
}
LLM_PROMPT = (
    "你是音效素材命名助手。把输入里每个英文音效标题翻译成简洁的中文名称："
    "2 到 8 个汉字，像素材库里的短名字（例如 wind chimes→风铃，"
    "truck horn passing by→卡车喇叭驶过）；不要标点、不要括号、不要解释、"
    "不要英文单词；专有名词（品牌、地名）可以音译或保留。"
    "输入是 JSON 字符串数组，请输出**等长**的 JSON 字符串数组，只输出 JSON。"
)


class LLMError(Exception):
    pass


def llm_batch(phrases: list[str], model: str, key: str) -> dict[str, str]:
    """一次请求翻译一批短语，返回 {英文短语: 中文}。数量对不上就抛 LLMError。"""
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": LLM_PROMPT},
            {"role": "user", "content": json.dumps(phrases, ensure_ascii=False)},
        ],
        "temperature": 0.2,
        "max_tokens": 2000,
    }
    req = urllib.request.Request(
        LLM_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end < 0:
        raise LLMError("返回里没有 JSON 数组: " + text[:120])
    try:
        arr = json.loads(text[start:end + 1])
    except Exception as exc:
        raise LLMError(f"JSON 解析失败: {exc}") from exc
    if not isinstance(arr, list) or len(arr) != len(phrases):
        raise LLMError(f"数量不符: 期望 {len(phrases)}，拿到 {len(arr) if isinstance(arr, list) else '非数组'}")
    out: dict[str, str] = {}
    for en, zh in zip(phrases, arr):
        if isinstance(zh, str) and CJK_RE.search(zh):
            out[en] = tidy(safe_name(zh))
    return out


def prefill_llm(files: list[Path], cache: dict[str, str], model: str, key: str,
                batch_size: int = 30) -> tuple[int, int]:
    """把所有还没翻译的短语批量丢给大模型，写进缓存。返回 (新增条数, 失败批次数)。"""
    todo: list[str] = []
    seen: set[str] = set()
    for path in files:
        parsed = parse_name(path)
        if not parsed:
            continue
        tokens, _ = clean_tokens(parsed[0])
        tokens = prune(tokens)
        if not tokens:
            continue
        phrase = " ".join(tokens)
        low = phrase.lower()
        if "l:" + low in cache or low in seen:
            continue
        seen.add(low)
        todo.append(phrase)

    if not todo:
        log("  大模型：没有需要新翻的短语（全部命中缓存）")
        return 0, 0

    total_batches = (len(todo) + batch_size - 1) // batch_size
    log(f"  大模型：{len(todo)} 条短语，分 {total_batches} 批翻译（模型 {model}）")

    added = 0
    failed = 0
    for i in range(0, len(todo), batch_size):
        chunk = todo[i:i + batch_size]
        no = i // batch_size + 1
        try:
            result = llm_batch(chunk, model, key)
        except Exception as exc:
            failed += 1
            log(f"    [warn] 第 {no}/{total_batches} 批失败: {exc}")
            continue
        for en, zh in result.items():
            cache["l:" + en.lower()] = zh
            added += 1
        if no % 5 == 0 or no == total_batches:
            log(f"    已完成 {no}/{total_batches} 批，新增 {added} 条")
        time.sleep(0.2)
    return added, failed


def main() -> int:
    setup_stdout()
    ap = argparse.ArgumentParser(description="把音效文件名的英文改成中文")
    ap.add_argument("--src", default=str(DEFAULT_SRC), help="输入目录（只读）")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="输出目录（--apply 时才写）")
    ap.add_argument("--report", default=str(DEFAULT_REPORT), help="对照表输出目录")
    ap.add_argument("--cache", default=str(DEFAULT_CACHE), help="翻译缓存文件")
    ap.add_argument("--email", default="", help="MyMemory 可选邮箱，提高每日额度")
    ap.add_argument("--engine", default="auto",
                    choices=["auto", "llm", "mymemory", "dict"],
                    help="翻译引擎：auto=有百炼 key 就用大模型，否则 MyMemory")
    ap.add_argument("--model", default="qwen-flash", help="百炼模型名")
    ap.add_argument("--api-key", default="", help="百炼 key，默认读环境变量 DASHSCOPE_API_KEY")
    ap.add_argument("--apply", action="store_true", help="真正复制文件到 --out")
    ap.add_argument("--offline", action="store_true", help="只用内置词表，不联网")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个文件（0=全部）")
    ap.add_argument("--sleep", type=float, default=0.15, help="每次请求后的等待秒数")
    args = ap.parse_args()

    src = Path(args.src)
    out = Path(args.out)
    report_dir = Path(args.report)
    if not src.exists():
        log(f"[错误] 输入目录不存在: {src}")
        return 2

    files = sorted(p for p in src.rglob("*.mp3") if p.is_file())
    if args.limit:
        files = files[: args.limit]
    if not files:
        log(f"[错误] {src} 里没有 mp3")
        return 2

    log(f"输入: {src}")
    log(f"文件: {len(files)} 个")
    log(f"模式: {'真正写入 → ' + str(out) if args.apply else '演练（不改文件）'}")

    key = args.api_key or os.environ.get("DASHSCOPE_API_KEY", "")
    engine = args.engine
    if args.offline:
        engine = "dict"
    elif engine == "auto":
        engine = "llm" if key else "mymemory"
    if engine == "llm" and not key:
        log("[错误] 选了 --engine llm 但没找到 key：设环境变量 DASHSCOPE_API_KEY 或传 --api-key")
        return 2

    log("翻译: " + ENGINE_LABEL[engine])

    tr = Translator(Path(args.cache), args.sleep, args.offline or engine == "dict", args.email)
    manifest = load_manifest()
    report_dir.mkdir(parents=True, exist_ok=True)

    if engine == "llm":
        added, failed = prefill_llm(files, tr.cache, args.model, key)
        if added:
            tr.save()
        if failed:
            log(f"  大模型：有 {failed} 批失败，这些条目会退回词表/英文")

    rows: list[dict] = []
    used: set[str] = set()
    counts = {"ok": 0, "partial": 0, "keep": 0, "empty": 0, "skipped": 0, "code_like": 0}
    total = len(files)
    started = time.time()

    try:
        for i, path in enumerate(files, 1):
            if i % 25 == 1:
                spent = time.time() - started
                log(f"  处理中 {i}/{total} … 已查 {tr.queries} 次，缓存命中 {tr.hits}，用时 {spent:.0f}s")
            parsed = parse_name(path)
            if not parsed:
                counts["skipped"] += 1
                rows.append({
                    "category": path.parent.name, "old_name": path.name,
                    "new_name": "", "status": "skipped", "raw_title": "",
                    "creator": "", "license": "", "source_url": "", "tokens": "",
                })
                continue

            slug, uid = parsed
            tokens, code_like = clean_tokens(slug)
            zh, status, unknown = compose(tokens, tr)
            if code_like:
                counts["code_like"] += 1
                if status == "ok":
                    status = "code_like"
            if not zh:
                zh, status = slug, "keep"

            base = shorten(safe_name(zh) or slug)
            new_name = f"{base}_freesound-{uid}_.mp3"
            if new_name.lower() in used:
                n = 2
                while f"{base}-{n}_freesound-{uid}_.mp3".lower() in used:
                    n += 1
                new_name = f"{base}-{n}_freesound-{uid}_.mp3"
            used.add(new_name.lower())

            meta = manifest.get(uid, {})
            rows.append({
                "category": path.parent.name,
                "old_name": path.name,
                "new_name": new_name,
                "status": status,
                "raw_title": meta.get("title", ""),
                "creator": meta.get("creator", ""),
                "license": (str(meta.get("license", "")) + " "
                            + str(meta.get("license_version", ""))).strip(),
                "source_url": meta.get("foreign_landing_url", ""),
                "tokens": " ".join(tokens),
            })
            counts[status if status in counts else "ok"] += 1

            if args.apply:
                rel = path.parent.relative_to(src)
                dest_dir = out / rel
                dest_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest_dir / new_name)
    except KeyboardInterrupt:
        log("\n手动中断，已处理的部分照样写入对照表。")
    finally:
        tr.save()

    if not rows:
        log("没有可处理的行。")
        return 1

    csv_path = report_dir / "zh_mapping.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    todo = [r for r in rows if r["status"] in {"partial", "keep", "code_like", "empty"}]
    todo_path = report_dir / "zh_todo.csv"
    if todo:
        with todo_path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(todo[0].keys()))
            w.writeheader()
            w.writerows(todo)

    log("")
    log("完成。")
    log(f"  正常: {counts['ok']}   含英文残留: {counts['partial']}   "
        f"编号类: {counts['code_like']}   无法解析: {counts['skipped']}")
    log(f"  查接口: {tr.queries} 次   缓存/词表命中: {tr.hits}   失败: {tr.failures}")
    log(f"  对照表: {csv_path}")
    if todo:
        log(f"  需人工看: {todo_path}（{len(todo)} 条）")
    if args.apply:
        log(f"  输出目录: {out}")
    else:
        log("  演练模式：没有改动任何文件。确认对照表没问题后加 --apply 真正执行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
