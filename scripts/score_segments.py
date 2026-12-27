#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""逐字稿卖点评分与 P0-P3 定级（v4.0.0，2026-12-27）。

v4.0.0 变更（不改动冻结的评分权重与 P0≥80 / P1≥68 / P2≥54 阈值）：
- 新增“去营销感种草分”辅助诊断列（种草分_v32 / 种草诊断_v32 / 喊麦词提示）；
- 负面标记：强营销喊麦词（所有宝贝/绝绝子/一定要/调了50次/闭眼入/亏本）；
- 正面加标：向往场景/被夸代入、第一人称偏爱理由、一衣多穿、参数翻译/向上塑品、利他选色/选码、真实履约数字。

v2.8.0 变更（不改动冻结的评分权重与 P0≥80 / P1≥68 / P2≥54 阈值）：
- 新增 `INCIDENT_NOISE` 直播事故/设备口癖黑名单（被踢出去/限流/卡了/那个账号/断播等）→ 硬降 P3；
- 新增 `FILLER_HEAD` 首句口癖填充检测与 `GENERIC_PRICE_HOOK` 泛价格钩子提示；
- 新增 `首句诊断` 字段（PASS / 直播事故 / 半句开场 / 口癖填充 / 泛价格钩子），直接服务于前 3 秒留存质检。

v2.5 变更：
- 新增 v25 评分：首句完整 / 人群场景 / 证据动作 / CTA / 合规 五个维度，权重 100；
- 新增硬门槛：<18s 进 SUPPORT；首句半句最高 P2；无人群场景最高 P1；无证据/无 CTA 最高 P2；合规风险降一档；
- 旧 v2 评分保留为 评分v2/优先级v2，默认 --scoring v25，可用 --scoring v2 复现历史结果。
"""
import argparse
import collections
import csv
import json
import re
import sys
from pathlib import Path

CATS = {
    "工艺证据": r"工艺|面料|里布|里衬|内衬|内里|暗扣|磁吸|扣子|扣门|机洗|手洗|一整张|整张|一格一绒|一格一棉|一格一|不跑绒|跑绒|钻绒|走线|做工|细节|专柜|品质|质感|珠光|缎|丝绒|极光黑|起球|静电|粘毛|摩擦|不扎|固定|填充|棉花|白鸭绒|充绒|克重|厚实|加厚|耐磨|防伪|溯源|拉链|口袋|领口|小立领|飘带|系带|包边|钮扣|按扣|植绒|绒面|真丝|桑蚕|羊毛|羊绒|呢子|双面呢|棉服|羽绒|绒毛|走线|车线|缝",
    "显瘦版型": r"显瘦|遮肉|遮|正肩|肩线|溜肩|版型|腰|胯|大腿|屁股|妈妈臀|富贵包|斜方肌|梨形|苹果|比例|显高|垂感|挺括|不臃肿|宽松|收腰|捏褶|衣长|长度|显腿长|显脖子|显脸小|显薄|背薄|不显胖|显胖|显壮|空隙|余量|轮廓|塑形|直筒|a字|A字|廓形|落肩|插肩",
    "保暖材质": r"零下|保暖|羽绒|羊毛|加绒|加厚|防风|袖口|温度|暖和|东北|冬天|冷的|抗寒|抗冻|蓄热|锁温|轻暖|\d+度|零度|北方",
    "尺码人群": r"斤|身高|体重|尺码|码数|穿几码|S码|M码|L码|XL|2XL|3XL|4XL|肤色|黄皮|黑皮|白皮|橄榄皮|年龄|宝妈|小个子|高个子|微胖|偏胖|胖|瘦|码|孕妇|大码",
    "场景搭配": r"搭|配|通勤|过年|拜年|聚会|室内|单穿|叠穿|裙子|裤子|上班|出门|日常|场合|饭局|圣诞|跨年|见家长|外套|毛衣|鞋|包|逛街|约会|拍照|度假|旅行|居家",
    "价值信任": r"129|149|199|299|399|499|599|699|便宜|划算|专柜|价格|性价比|之前买|回头客|复购|客人|老客|卖|件|工厂|直营|自留|值|现货|超值|划算|天花板|同款|别家|别人家|直播间|抖音|比",
}
HARD = re.compile(r"一整张|整张|一格一绒|一格一棉|暗扣|磁吸|机洗|手洗|不跑绒|跑绒|钻绒|珠光|极光黑|静电|粘毛|起球|白鸭绒|充绒|克重|\d+克|\d+公分|\d+厘米|零下|防风|松紧|固定|捏褶|收腰|专柜|防伪|溯源|羊毛|桑蚕|双面呢|珠光缎")
HOOK = re.compile(r"为什么|怎么|知道吗|是不是|你们|姐妹|告诉你|发现|居然|竟然|只要|才是|千万别|一定|记住|说实话|真的|对不对|有没有|什么叫|你们知道|猜")
RISK = re.compile(r"最[好棒高强低价值]|第一|绝对|100%|全网|顶级|唯一|永久|国家级|史上|万能|治愈|包治|此生|必须买|闭眼入")
CHECK = re.compile(r"\d+块|\d+元|\d+条|\d+米|改了?价|链接|上车|扣[0-9一二三]|一号|二号|几号|库存|拍了|拍下|下单|关注|券|包邮|送|买回去")
BONUS = {"工艺证据": 8, "显瘦版型": 7, "保暖材质": 6, "尺码人群": 3, "场景搭配": 4, "价值信任": 2}

# ---- v2.5 内容层五个维度 ----
AUDIENCE = re.compile(r"\d+\s*斤|\d+\s*岁|身高|体重|肩宽|胯围|肚子|小肚子|手臂|后背|脖子|斜方肌|富贵包|梨形|苹果型|微胖|大码|妈妈臀|腿粗|有肉|丰满|1[3-8]0")
SCENE = re.compile(r"通勤|聚会|过年|拜年|走亲戚|喝喜酒|接孩子|上班|逛街|约会|居家|圣诞|跨年|降温|南方|东北|室内|出门|日常|旅游|拍照")
EVIDENCE_ACT = re.compile(r"打灯|转身|侧面|背面|坐下|抬手|弯腰|机洗|水洗|粘毛|拉扯|摩擦|实测|对比|近看|上身|试穿|脱外套|揉|捏")
CTA = re.compile(r"评论区|留言|小黄车|购物车|链接|一号|1号|拍|选码|尺码表|收藏|码数")
FRAG_HEAD = re.compile(r"^\s*(这|那|它|然后|就是|因为|所以|而且|但是|还有|给你们|后面|这个|那个|我跟你讲)")
TEMP = re.compile(r"零下\s*(?:\d+|十|二十|三十)\s*(?:度|℃|°[cC](?![A-Za-z]))?|零上\s*\d+\s*(?:度|℃|°[cC](?![A-Za-z]))?|-\s*\d+\s*(?:度|℃|°[cC](?![A-Za-z]))|(?<![A-Za-z0-9])\d+\s*(?:度|℃|°[cC](?![A-Za-z]))")
PRICE_CMP = re.compile(r"别家|别人家|全网最低|最便宜|外面卖|专柜.*\d+")
FABRIC_100_OK = re.compile(r"100\s*%\s*(?:白鸭绒|灰鸭绒|鹅绒|鸭绒|纯棉|全棉|棉|桑蚕丝|真丝|羊毛|羊绒|涤纶|聚酯(?:纤维)?|锦纶|氨纶|莫代尔|粘纤|丝绒|亚麻|苎麻|醋酸|天丝|再生纤维素)")
ABS_CLAIM = re.compile(r"不跑棉|不跑绒|不成坨|机洗不成坨|不泛白|极致黑|奢侈黑|零下\s*(?:20|二十)\s*[度℃°cC]?|-\s*20\s*[度℃°cC]|不粘毛|不粘灰|不起球|不掉色|不褪色|不缩水|永久|绝对|100\s*%|第一|最好|最强")
QUESTION = re.compile(r"[？?]|吗|怎么|为什么|居然|竟然|别再|千万别|是不是|难道|有没有")
BONUS25 = {"工艺证据": 6, "显瘦版型": 6, "保暖材质": 6, "尺码人群": 5, "场景搭配": 5, "价值信任": 4}
PRI_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "SUPPORT": 4}

# ---- v2.8 新增：直播事故黑名单 & 首句口癖/泛价格钩子 ----
INCIDENT_NOISE = re.compile(
    r"被踢(?:出去|了)|限流|卡了|掉了|断播|黑屏|违禁|违规|那个账号|信号不好|听得到吗|能听到吗|卡不卡|重开|刷新"
)
FILLER_HEAD = re.compile(
    r"(?:那个那个|就是就是|什么那个|我们家卖得便宜真的是|真的真的|呃{2,}|嗯{2,}|啊{2,})"
)
GENERIC_PRICE_HOOK = re.compile(
    r"物超所值|太值了|真的划算|便宜到|亏本卖|没赚什么钱|赚得少"
)
PAINPOINT_ANCHOR = re.compile(
    r"\d+\s*岁|\d+\s*斤|显瘦|遮肉|后背|背后|小肚子|肚子|副乳|妈妈臀|肩宽|手臂|富贵包|斜方肌|胯|臃肿"
)
# ---- v2.9 新增：反尺码型弱钩子闸门（防止 0-3s 只报码数/体重劝退泛人群） ----
SIZE_INSTRUCTION = re.compile(
    r"(?:XXL|2XL|3XL|4XL|XL|[LM]码|拍小|拍大|往小拍|往大拍|卡码|穿\s*\d*\s*(?:XXL|2XL|3XL|4XL|XL|[LM]码)|买\s*\d*\s*(?:XXL|2XL|3XL|4XL|XL|[LM]码)|\d+\s*斤.*(?:买|穿|拍))"
)
BEAUTY_PAIN_RESULT = re.compile(
    r"显瘦|遮肉|遮胯|露胯|显薄|藏肉|不臃肿|不显壮|不显胖|显气质|气质|素颜|不会穿搭|懒得穿搭|出门|过年|拜年|通勤|聚会|不粘毛|好打理|省心|显高|不压个子|优雅|体面|保暖|防风"
)



NEG_OPENING = re.compile(r"^\s*(?:不是说那种|不是那种|不要再|别再|千万不要|别买)")

# ---- v4.0.0 新增：去营销感种草诊断（仅作辅助诊断列，不改动冻结的 P0/P1/P2 评分权重） ----
HARD_SELL_NOISE = re.compile(
    r"所有宝贝(?:看过来)?|绝绝子|一定要买|一定要|非常大气|调了\s*50\s*次(?:色)?|闭眼入|亏本"
)
SEEDING_SIGNALS = {
    "向往场景": re.compile(r"走亲戚|被夸|显年轻|素颜|出门|体面|被问链接|聚会|旅游|喝喜酒|过年|拜年"),
    "第一人称理由": re.compile(r"我(?:个人|自己)?(?:更)?推荐|我最喜欢|为什么喜欢|实话实说|不挑素颜|显白|藏肉|好打理"),
    "一衣多穿": re.compile(r"一衣多穿|叠穿|单穿|温柔|通勤|洋气|搭裙|搭裤|多种穿法"),
    "参数翻译": re.compile(r"别人\s*\d+\s*支|这件\s*\d+\s*支|不溜肩|显薄|不勒肚子|坐下不勒|细滑|软糯|更有垂感|垂感"),
    "利他决策": re.compile(r"纠结.*就选|怕.*就选|建议选|适合.*(?:姐妹|宝妈|梨形|苹果)|黄皮选|微胖选"),
    "履约数字": re.compile(r"明天\s*\d+\s*点前发|今天拍明天发|\d+\s*小时(?:内)?发|运费险|7\s*天无理由|七天无理由"),
}


def diagnose_seeding_v32(text: str) -> dict:
    """计算反营销种草诊断分（0-100，基线 50），供选片与复盘筛选，不影响冻结 P0-P3 权重。"""
    t = str(text or "")
    neg_hits = sorted(set(HARD_SELL_NOISE.findall(t)))
    pos_tags = [name for name, rx in SEEDING_SIGNALS.items() if rx.search(t)]
    score = 50 + min(50, len(pos_tags) * 10) - min(45, len(neg_hits) * 15)
    score = max(0, min(100, score))
    parts = []
    if neg_hits:
        parts.append("喊麦词:" + ",".join(neg_hits))
    if pos_tags:
        parts.append("正向:" + ",".join(pos_tags))
    diag = "PASS" if not parts else ";".join(parts)
    if neg_hits and not pos_tags:
        diag = "LOW_SEEDING;" + diag
    return {
        "种草分_v32": str(score),
        "种草诊断_v32": diag,
        "喊麦词提示": ",".join(neg_hits),
    }



def is_size_only_hook(text: str) -> bool:
    """标题/首句仅含尺码/体重指令而缺少变美/痛点/场景结果词。"""
    t = (text or "").strip()
    if not t:
        return False
    return bool(SIZE_INSTRUCTION.search(t)) and not bool(BEAUTY_PAIN_RESULT.search(t))



DEFAULT_GLOSSARY = Path(__file__).resolve().parent.parent / "assets" / "asr_glossary.json"


def load_asr_glossary(path: Path = None) -> dict:
    p = path or DEFAULT_GLOSSARY
    if p and Path(p).exists():
        return json.loads(Path(p).read_text(encoding="utf-8"))
    return {}


def apply_asr_glossary(text: str, glossary: dict = None) -> tuple:
    """用 ASR 常见错别字词典单趟最长匹配归一化文本，防止链式二次替换。"""
    g = glossary if glossary is not None else load_asr_glossary()
    out = str(text or "")
    if not g or not out:
        return out, []
    keys = sorted((k for k in g if k), key=len, reverse=True)
    if not keys:
        return out, []
    rx = re.compile("|".join(re.escape(k) for k in keys))
    hits = []

    def _sub(m):
        bad = m.group(0)
        good = g[bad]
        hits.append(f"{bad}->{good}")
        return good

    return rx.sub(_sub, out), hits


def analyze(text):
    hits = {k: re.findall(p, text) for k, p in CATS.items()}
    counts = {k: len(v) for k, v in hits.items()}
    order = sorted(counts.items(), key=lambda kv: -kv[1])
    main = order[0][0] if order and order[0][1] > 0 else "无卖点/闲聊"
    sub = order[1][0] if len(order) > 1 and order[1][1] > 0 else ""
    return main, sub, counts


def first_cue(text):
    text = (text or "").strip()
    parts = [x.strip() for x in re.split(r"[。！？!?/]", text) if x.strip()]
    return (parts[0] if parts else "")[:36]


def is_fragment(first):
    if len(first) < 6:
        return True
    if FRAG_HEAD.match(first):
        return True
    if first.endswith(("的", "着", "了", "话", "然后", "就是", "但是", "因为", "所以")):
        return True
    return False


def diagnose_opening(text, first):
    """v2.8 首句与整段事故诊断（不改权重，仅输出诊断标签与硬门槛依据）。"""
    flags = []
    if INCIDENT_NOISE.search(text):
        flags.append("直播事故")
    if is_fragment(first):
        flags.append("半句开场")
    if FILLER_HEAD.search(first):
        flags.append("口癖填充")
    if GENERIC_PRICE_HOOK.search(first) and not PAINPOINT_ANCHOR.search(first):
        flags.append("泛价格钩子")
    if is_size_only_hook(first):
        flags.append("尺码型弱钩子")
    if NEG_OPENING.search(first) and not BEAUTY_PAIN_RESULT.search(first):
        flags.append("否定句开场")
    return "PASS" if not flags else ";".join(flags)


def score_one(text, dur, orig=0.0, cue_mode="slash"):
    """v2 旧口径，保留用于历史复现与对比。"""
    main, sub, counts = analyze(text)
    if cue_mode == "slash":
        ncue = text.count(" / ") + 1
    elif " / " in text:
        ncue = text.count(" / ") + 1
    elif "。" in text:
        ncue = len([x for x in re.split(r"[。！？]", text) if x.strip()]) or 1
    else:
        ncue = max(1, round(dur / 1.6))
    sell = sum(v for k, v in counts.items() if k != "无卖点/闲聊")
    hard = len(HARD.findall(text)); hook = 1 if HOOK.search(text) else 0
    density = sell / max(1, ncue)
    if sell == 0 or main == "无卖点/闲聊":
        s = 6 + orig * 0.2
        parts = f"无卖点词：6+原评分{orig:.1f}×0.2"
    else:
        dur_s = min(1.0, dur / 20.0) * 15
        sell_s = min(1.0, sell / 6.0) * 15
        hard_s = min(1.0, hard / 4.0) * 20
        dens_s = min(1.0, density / 2.5) * 12
        hook_s = 4.0 if hook else 0.0
        cat_s = float(BONUS.get(main, 0))
        s = min(100.0, dur_s + sell_s + hard_s + dens_s + hook_s + cat_s + 10 + orig * 0.2)
        parts = f"时长{dur_s:.1f}+卖点{sell_s:.1f}+硬证{hard_s:.1f}+密度{dens_s:.1f}+钩子{hook_s:.0f}+主类{cat_s:.0f}+基础10+原评{orig*0.2:.1f}"
    s = round(s, 1)
    pri = "P0" if s >= 80 else "P1" if s >= 68 else "P2" if s >= 54 else "P3"
    comp = "合规风险词:" + ",".join(sorted(set(RISK.findall(text)))) if RISK.search(text) else ""
    chk = "含价格/交易词，需复核" if CHECK.search(text) else ""
    return dict(主类=main, 副类=sub, 卖点词数=sell, 硬证据词=hard, 卖点密度=f"{density:.2f}",
                钩子="有" if hook else "", 评分=f"{s:.1f}", 优先级=pri, 合规提示=comp, 复核提示=chk, 评分构成=parts)


def _cap(pri, cap_to):
    return pri if PRI_ORDER[pri] >= PRI_ORDER[cap_to] else cap_to


def score_v25(text, dur, orig=0.0, cue_mode="slash"):
    """v2.5–v3.1 口径：先过 ASR 错别字词典，再跑五维 + 硬门槛 + 事故/口癖/否定句诊断。"""
    text, _gl_hits = apply_asr_glossary(text)
    main, sub, counts = analyze(text)
    if cue_mode == "slash":
        ncue = text.count(" / ") + 1
    elif " / " in text:
        ncue = text.count(" / ") + 1
    elif "。" in text:
        ncue = len([x for x in re.split(r"[。！？]", text) if x.strip()]) or 1
    else:
        ncue = max(1, round(dur / 1.6))
    sell = sum(v for k, v in counts.items() if k != "无卖点/闲聊")
    density = sell / max(1, ncue)
    first = first_cue(text)
    complete = 0 if is_fragment(first) else 1
    opening_diag = diagnose_opening(text, first)
    incident_hits = sorted(set(INCIDENT_NOISE.findall(text)))
    aud = 1 if AUDIENCE.search(text) else 0
    scene = 1 if SCENE.search(text) else 0
    ev = len(EVIDENCE_ACT.findall(text))
    cta = 1 if CTA.search(text) else 0
    q = 1 if QUESTION.search(text) else 0
    hook = (5 if (aud or scene) else 0) + (5 if q else 0)
    risk_hits = []
    sanitized_text = FABRIC_100_OK.sub("", text)
    for label, rx in (("RISK", RISK), ("PRICE_CMP", PRICE_CMP), ("ABS", ABS_CLAIM)):
        hits = sorted(set(rx.findall(sanitized_text)))
        if hits:
            risk_hits.append(f"{label}:{','.join(hits[:3])}")
    if re.search(r"棉服|整张棉|一整张棉", text) and re.search(r"不跑绒|跑绒|钻绒", text):
        risk_hits.append("CATEGORY_MISMATCH_COTTON_DOWN")
    temp_hits = sorted(set(TEMP.findall(text)))
    comp_ok = 0 if risk_hits else 1

    if sell == 0 or main == "无卖点/闲聊":
        s = 6 + orig * 0.05
        parts = f"无卖点词：6+原评分{orig:.1f}×0.05"
    else:
        dur_s = min(1.0, dur / 30.0) * 10
        sell_s = min(1.0, sell / 6.0) * 10
        ev_s = min(1.0, ev / 3.0) * 12
        dens_s = min(1.0, density / 2.5) * 8
        hook_s = float(hook)
        comp_s = 8.0 if complete else 0.0
        aud_s = 8.0 if (aud or scene) else 0.0
        cta_s = 8.0 if cta else 0.0
        cat_s = float(BONUS25.get(main, 0))
        risk_s = 5.0 if comp_ok else 0.0
        s = min(100.0, dur_s + sell_s + ev_s + dens_s + hook_s + comp_s + aud_s + cta_s + cat_s + risk_s + 10 + orig * 0.05)
        parts = (f"时长{dur_s:.1f}+卖点{sell_s:.1f}+证据{ev_s:.1f}+密度{dens_s:.1f}+钩子{hook_s:.0f}"
                 f"+首句{comp_s:.0f}+人群场景{aud_s:.0f}+CTA{cta_s:.0f}+主类{cat_s:.0f}+合规{risk_s:.0f}+基础10+原评{orig*0.05:.1f}")
    s = round(s, 1)
    pri = "P0" if s >= 80 else "P1" if s >= 68 else "P2" if s >= 54 else "P3"
    reasons = []
    if dur < 18:
        pri = "SUPPORT"
        reasons.append("时长<18s")
    else:
        if incident_hits:
            pri = _cap(pri, "P3"); reasons.append(f"直播事故:{','.join(incident_hits[:2])}")
        if is_size_only_hook(first):
            pri = _cap(pri, "P1"); reasons.append("尺码型弱钩子(禁进P0主种草)")
        if not complete:
            pri = _cap(pri, "P2"); reasons.append("首句半句")
        if not (aud or scene):
            pri = _cap(pri, "P1"); reasons.append("无人群/场景")
        if ev == 0:
            pri = _cap(pri, "P2"); reasons.append("无证据动作")
        if not cta:
            pri = _cap(pri, "P2"); reasons.append("无CTA")
        if risk_hits:
            nxt = {"P0": "P1", "P1": "P2", "P2": "P3", "P3": "P3"}[pri]
            pri = nxt; reasons.append("合规风险降档")
    comp = ";".join(risk_hits + ([f"TEMP:{','.join(temp_hits[:3])}(需核对源口播)"] if temp_hits else []))
    return {
        "首句": first,
        "首句完整": "是" if complete else "否",
        "首句诊断": opening_diag,
        "人群场景": "是" if (aud or scene) else "否",
        "证据动作": ev,
        "CTA": "有" if cta else "",
        "钩子v25": f"{hook:.0f}",
        "合规v25": comp,
        "评分v25": f"{s:.1f}",
        "优先级v25": pri,
        "硬门槛": "FAIL:" + ";".join(reasons) if reasons else "PASS",
        "降档原因": ";".join(reasons),
        "评分构成v25": parts,
        **diagnose_seeding_v32(text),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv_path")
    ap.add_argument("-o", "--output", default="")
    ap.add_argument("--dedupe", action="store_true", help="同源时间重叠>40%% 的长留短压（需要 源视频/入点/出点/时长秒 列）")
    ap.add_argument("--cue-mode", choices=["slash", "auto"], default="slash",
                    help="slash=默认以「 / 」分隔计算分句数；auto=无分隔符时按句号/时长估算")
    ap.add_argument("--scoring", choices=["v2", "v25"], default="v25", help="v25=内容层五维（默认）；v2=旧口径")
    args = ap.parse_args()
    rows = list(csv.DictReader(open(args.csv_path, encoding="utf-8-sig")))
    out = []
    for r in rows:
        text = r.get("文本") or r.get("净段文本") or ""
        dur = float(r.get("时长秒") or r.get("净段时长") or 0 or 0)
        orig = float(r.get("原评分") or r.get("原内容评分") or 0 or 0)
        old = score_one(text, dur, orig, args.cue_mode)
        new = score_v25(text, dur, orig, args.cue_mode)
        rr = dict(r)
        rr.update(old)
        rr.update(new)
        rr["评分v2"] = old["评分"]
        rr["优先级v2"] = old["优先级"]
        rr["评分版本"] = "v2.5" if args.scoring == "v25" else "v2"
        if args.scoring == "v25":
            rr["评分"] = new["评分v25"]
            rr["优先级"] = new["优先级v25"]
        rr["_dur"] = dur
        out.append(rr)
    notes = collections.Counter()
    if args.dedupe and rows and "入点" in rows[0]:
        def tc(v):
            v = str(v).strip()
            if ":" in v:
                p = v.split(":"); return int(p[0]) * 3600 + int(p[1]) * 60 + float(p[2])
            return float(v)
        out.sort(key=lambda x: (-x["_dur"], -float(x["评分"])))
        kept = []
        for r in out:
            a, b = tc(r["入点"]), tc(r["出点"]); d = b - a; hit = None
            for k in kept:
                if k.get("源视频", "") != r.get("源视频", ""):
                    continue
                ov = min(b, tc(k["出点"])) - max(a, tc(k["入点"]))
                if ov > 0.4 * min(d, k["_dur"]):
                    hit = k; break
            r["判定说明"] = ""
            if hit:
                r["判定说明"] = f"与{hit.get('素材ID', hit.get('编号',''))}时间重叠(留长版)"
                if r["优先级"] in ("P0", "P1"):
                    r["优先级"] = "P3"; r["判定说明"] += f"，从原档降为P3"
                notes["重叠"] += 1
            else:
                kept.append(r)
    out.sort(key=lambda x: (-float(x["评分"]), str(x.get("素材ID", ""))))
    cols = [c for c in out[0].keys() if not c.startswith("_")]
    outp = Path(args.output) if args.output else Path(args.csv_path).with_name(Path(args.csv_path).stem + "_评级.csv")
    with open(outp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore"); w.writeheader(); w.writerows(out)
    print("saved", outp)
    print("评分版本", args.scoring, "优先级", dict(collections.Counter(x["优先级"] for x in out)),
          "旧口径", dict(collections.Counter(x["优先级v2"] for x in out)), "notes", dict(notes))


if __name__ == "__main__":
    main()
