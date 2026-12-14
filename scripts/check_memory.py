"""Run a seven-turn memory demonstration against a local MOEX API."""
import argparse
import os

import requests


QUESTIONS = [
    "Проверь тикер SBER с 2024-01-01 по 2025-12-31. SMA(20) и SMA(50). "
    "Капитал 750000, комиссия 7 б.п. Мне важна минимальная просадка.",
    "Попробуй покороче, пусть будут окна 10 и 30. Остальное оставь.",
    "Сравни первую и вторую версии по доходности.",
    "Покажи историю всех проверенных стратегий.",
    "Возьми первую стратегию и удвой комиссию, сохрани все остальные условия.",
    "Увеличь капитал вдвое относительно последнего расчёта.",
    "Сравни версии 1 и 3 по моему приоритету из начала разговора. Какой вариант лидирует?",
]


def check(client, url, pause=False):
    def call(method, path, **kwargs):
        response = client.request(method, url + path, timeout=195, **kwargs)
        response.raise_for_status()
        return response.json()

    path = "/sessions/" + call("POST", "/sessions")["session_id"]
    for index, text in enumerate(QUESTIONS, 1):
        if pause and index in (5, 7):
            input("Перезапустите API с той же базой и нажмите Enter. ")
        print(f"\n{index}. {text}", flush=True)
        answer = call("POST", path + "/messages", json={"text": text})
        print(answer["reply"], flush=True)
        state = call("GET", path)
        memory = state["memory"]
        if len(memory["versions"]) != [1, 2, 2, 2, 3, 4, 4][index - 1]:
            raise ValueError("Нарушена нумерация версий")
        if index in (3, 4, 7):
            result = answer["memory_result"]
            expected = [1, 3] if index == 7 else [1, 2]
            if [v["version"] for v in result["versions"]] != expected or ("total" in result) != (index == 4):
                raise ValueError("Выбраны неверные версии или инструмент")
        else:
            spec = answer["strategy"]
            expected = (10, 30) if index == 2 else (20, 50)
            if (spec["ticker"] != "SBER" or (spec["fast_window"], spec["slow_window"]) != expected
                    or spec["initial_capital_rub"] != (1500000 if index == 6 else 750000)
                    or spec["fee_bps"] != (14 if index >= 5 else 7)
                    or answer["result"]["crosscheck"] != "PASS"):
                raise ValueError("Параметры или сверка не совпали")
    if len(state["history"]) != 14 or not memory["summary"] or not memory["through_id"]:
        raise ValueError("Проверьте сохранение диалога и сжатие")
    if memory["preference"] != "drawdown" or result["metric"] != "drawdown":
        raise ValueError("Исходный критерий сравнения потерян")
    print("Резюме:", memory["summary"])
    print("Критерий:", result["metric"])
    print("PASS — 7 запросов, 4 версии, 14 сообщений")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--pause", action="store_true", help="Паузы для перезапуска API")
    args = parser.parse_args()
    with requests.Session() as client:
        client.headers.update(Authorization="Bearer " + os.environ["MOEX_TOKEN_ALICE"])
        check(client, f"http://127.0.0.1:{args.port}", args.pause)


if __name__ == "__main__":
    main()
