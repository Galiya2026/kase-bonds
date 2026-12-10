#!/usr/bin/env python3
"""Стакан заявок (книга ордеров) из Freedom Broker (Tradernet WebSocket) -> data.json.

Только ЧТЕНИЕ: подписка orderBook, никаких торговых команд.
Ключи берутся ТОЛЬКО из переменных окружения FB_PUBLIC_KEY / FB_PRIVATE_KEY (GitHub Secrets) и нигде не печатаются.
Если ключей нет или что-то пошло не так, скрипт завершается без ошибки, data.json остаётся как был.
Результат: у выпуска появляется поле "stakan": {"vol": млн ₸ продавца в диапазоне цен, "qty": штук, "t": время, "p": лучшая цена продажи, "rows": ...}
"""
import hmac, hashlib, json, os, sys, time, datetime as dt
from urllib.parse import urlencode

DATA = os.environ.get("DATA_FILE", "data.json")
HOST = os.environ.get("FB_WS_HOST", "wss://wss.tradernet.com/")
PRICE_MIN, PRICE_MAX = 98.0, 102.0
TERM_MIN = 6                    # месяцев
NOMINAL_USD = 100.0             # USD-выпуски: номинал 100 $ (ORBSB6 по данным Freedom)
NOMINAL = 1000.0                # 1 штука = 1000 ₸ (проверено по стакану ORBSB8)
WAIT_SEC = int(os.environ.get("FB_WAIT", "15"))   # ожидание на одну порцию, сек
CHUNK = int(os.environ.get("FB_CHUNK", "40"))


def ws_ticker(t):
    return t.upper() + ".KZ"


def pick(data):
    """Какие выпуски запрашивать: корпоративные, срок >= 6 мес, цена около 98-102."""
    res = []
    for c in data["companies"]:
        if c.get("kind") == "gov":
            continue
        for b in c["bonds"]:
            if (b.get("termMonths") or 0) < TERM_MIN:
                continue
            p = (b.get("ask") or {}).get("price") or b.get("price")
            if p is None or not (PRICE_MIN - 1 <= p <= PRICE_MAX + 1):
                continue
            res.append(b)
    return res


def summarize(rows, nominal=NOMINAL):
    asks = [r for r in rows if r.get("s") == "S"]
    inr = [r for r in asks if PRICE_MIN <= r["p"] <= PRICE_MAX]
    qty = sum(r.get("q", 0) for r in inr)
    best = min((r["p"] for r in asks), default=None)
    top = max((r.get("q", 0) for r in inr), default=0)          # самая крупная одна заявка в диапазоне
    return {"qty": qty, "vol": round(qty * nominal / 1e6, 3), "p": best, "rows": len(rows), "top": top}


def run(url, tickers, wait, by=None):
    """Подписка на тикеры; возвращает (снимки, счётчик событий, образцы сообщений без стакана)."""
    from websockets.sync.client import connect
    got, events, samples = {}, {}, []
    try:
        with connect(url, open_timeout=20, close_timeout=5) as ws:
            # подписка заменяет предыдущую: идём порциями по CHUNK и ждём ответы по каждой порции
            for i in range(0, len(tickers), CHUNK):
                part = tickers[i:i + CHUNK]
                ws.send(json.dumps(["orderBook", part]))
                need = set(part)
                end = time.time() + wait
                while time.time() < end and need - set(got):
                    try:
                        msg = ws.recv(timeout=max(1, end - time.time()))
                    except TimeoutError:
                        break
                    try:
                        arr = json.loads(msg)
                        ev, d = arr[0], (arr[1] if len(arr) > 1 else None)   # у сервера бывает и третий элемент (wstm)
                    except Exception:
                        continue
                    events[ev] = events.get(ev, 0) + 1
                    if ev == "b" and isinstance(d, dict) and d.get("n") == 0:
                        got[d.get("i")] = d.get("ins", [])
                    elif ev not in ("b", "userData") and len(samples) < 5:   # userData содержит личные данные: никогда не печатаем
                        samples.append(str(msg)[:200])
    except Exception as e:                                   # без трейсбека: в нём мог бы оказаться адрес с ключом
        samples.append("connection: " + type(e).__name__ + " " + str(e)[:120].replace(url, "<url>"))
    return got, events, samples


def probe(url, base):
    """Диагностика, если стакан не пришёл: контрольный тикер и варианты написания."""
    print("--- Диагностика ---")
    variants = ["AAPL.US", "KCEL.KZ", "KZTK.KZ", "HSBK.KZ", base.upper() + ".KZ", base + ".KZ", base.upper(), base, base.upper() + ".KASE", base.upper() + ".KAZ"]
    for v in variants:
        got, events, samples = run(url, [v], 12)
        print(v, "->", "снимок есть, строк: %d" % len(next(iter(got.values()))) if got else "нет снимка", events, samples[:2])
    print("--- Конец диагностики ---")


def main():
    pub, priv = os.environ.get("FB_PUBLIC_KEY", "").strip(), os.environ.get("FB_PRIVATE_KEY", "").strip()
    if not pub or not priv:
        print("Ключи Freedom не заданы: стакан пропущен (останутся ручные объёмы).")
        return 0
    try:
        from websockets.sync.client import connect
    except ImportError:
        print("Нет пакета websockets: стакан пропущен.")
        return 0
    data = json.load(open(DATA, encoding="utf-8"))
    bonds = pick(data)
    if not bonds:
        print("Нет выпусков для запроса стакана.")
        return 0
    by = {ws_ticker(b["ticker"]): b for b in bonds}
    ts = str(int(time.time()))
    sig = hmac.new(priv.encode(), ts.encode(), hashlib.sha256).hexdigest()
    url = HOST + "?" + urlencode({"X-NtApi-PublicKey": pub, "X-NtApi-Sig": sig, "X-NtApi-Timestamp": ts})
    got, events, samples = run(url, list(by), WAIT_SEC, by)
    print("События:", events)
    if not got:
        print("Снимков стакана нет (возможно, ключи не приняты или рынок закрыт). Образцы сообщений:", samples)
        probe(url, "ORBSb8")
        return 0
    now = int(time.time() * 1000)
    for c in data["companies"]:
        for b in c["bonds"]:
            b.pop("stakan", None)
    nonempty = {tk: r for tk, r in got.items() if r and tk in by}   # пустой стакан = данных нет (рынок закрыт или никого): не затираем прежнее
    print(f"Ответов по выпускам: {len(got)}, из них с заявками в стакане: {len(nonempty)}")
    if not nonempty:
        print("Все стаканы пустые: вероятно, торги на KASE закрыты. data.json не менялся.")
        return 0
    for tk, rows in nonempty.items():
        s = summarize(rows, NOMINAL_USD if (by.get(tk) or {}).get("currency") == "USD" else NOMINAL)
        s["t"] = now
        by[tk]["stakan"] = s
    json.dump(data, open(DATA, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    withvol = sum(1 for b in by.values() if b.get("stakan", {}).get("vol"))
    print(f"Стакан записан по {len(nonempty)} из {len(by)} выпусков, с продавцом в диапазоне: {withvol}")
    for t in ("ORBSB8.KZ",):                                 # контрольный выпуск для сверки с приложением
        if t in nonempty:
            print("Контроль", t, by[t]["stakan"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
