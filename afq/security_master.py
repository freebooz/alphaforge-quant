"""Curated search hints. They must never join listings or establish historical identity."""

from .rooms import cached as lru_cache

# A mnemonic is not a vendor ID. One ticker can have several names or namespaces.
NAMES = {
    "NVDA": ("英伟达", "yingweida", "ywd", "辉达", "英伟达公司", "nvidia"),
    "AAPL": ("苹果", "pingguo", "pg", "苹果公司", "apple"),
    "MSFT": ("微软", "weiruan", "wr", "microsoft"),
    "META": ("脸书", "lianshu", "ls", "facebook", "FB"),
    "GOOGL": ("谷歌", "guge", "gg", "谷歌公司", "google", "alphabet"),
    "AMZN": ("亚马逊", "yamaxun", "ymx", "amazon"),
    "TSLA": ("特斯拉", "tesila", "tsl", "tesla"),
    "AMD": ("超威半导体", "chaoweibandaoti", "cwbdt", "超微", "advanced micro devices"),
    "INTC": ("英特尔", "yingteer", "yte", "intel"),
    "AVGO": ("博通", "botong", "bt", "broadcom"),
    "MU": ("美光", "meiguang", "mg", "micron"),
    "TSM": ("台积电", "taijidian", "tjd", "台湾积体电路", "taiwan semiconductor"),
    "ORCL": ("甲骨文", "jiaguwen", "jgw", "oracle"),
    "BABA": ("阿里巴巴", "alibaba", "albb", "阿里"),
    "KO": ("可口可乐", "kekoukele", "kkkl", "coca-cola"),
    "NFLX": ("奈飞", "naifei", "nf", "网飞", "netflix"),
    "BAC": ("美国银行", "meiguoyinhang", "mgyh", "bank of america"),
    "JPM": ("摩根大通", "mogendatong", "mgdt", "jpmorgan"),
    "WMT": ("沃尔玛", "woerma", "wem", "walmart"),
    "BRK.B": ("伯克希尔", "bokexier", "bkxe", "berkshire"),
    "DIS": ("迪士尼", "dishini", "dsn", "disney"),
    "V": ("维萨", "weisa", "ws", "visa"),
    "QQQ": ("纳指一百基金", "nazhiyibaijijin", "nzybjj", "纳指ETF"),
    "SPY": ("标普500基金", "biaopu500jijin", "bp500jj", "标普ETF"),
    "600519.SH": ("贵州茅台", "guizhoumaotai", "gzmt", "茅台", "maotai", "600519"),
    "000001.SZ": ("平安银行", "pinganyinhang", "payh", "000001"),
    "300750.SZ": ("宁德时代", "ningdeshidai", "ndsd", "300750"),
    "002594.SZ": ("比亚迪", "biyadi", "byd", "002594"),
}


@lru_cache(maxsize=512)
def hints(query):
    term = query.strip().casefold().replace(" ", "")
    if not term:
        return ()
    ranked = []
    for symbol, values in NAMES.items():
        for name in values:
            value = name.casefold().replace(" ", "")
            if value == term or (len(term) >= 2 and term in value):
                ranked.append((value != term, symbol))
                break
    return tuple(dict.fromkeys(code for _, code in sorted(ranked)))


def annotate(rows, archive, listing):
    for r in rows:
        version = archive if r.get("ticker") else listing
        r["reference"] = version["id"] + "/" + r["code"]
        r["alias"] = NAMES.get(r["code"], (None,))[0]
    return rows
