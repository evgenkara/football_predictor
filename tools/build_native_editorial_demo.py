"""Reproducible synthetic Russian video demo (no football DB or network)."""

import json
from pathlib import Path

from football.editorial_video import VideoScene, VideoStory
from football.editorial_premium import render_premium_story


def main():
    story = VideoStory(
        platform="youtube",
        slot="morning",
        topic="result",
        match_id=900000000,
        tournament_id=900000000,
        tournament="Вымышленная демо-лига",
        home_team="Северный клуб",
        away_team="Речной клуб",
        kickoff_utc="2026-11-17T19:00:00+00:00",
        provenance={
            "synthetic_demo": True,
            "fictional_teams": True,
            "not_real_football_data": True,
            "result": {"home": 2, "away": 1},
        },
        scenes=(
            VideoScene(
                "ДЕМО MAGICSCORE",
                "Северный клуб\n—\nРечной клуб",
                "Тестовая демонстрация генератора",
                "Это демонстрация футбольного видео Магикскор.",
            ),
            VideoScene(
                "ФИНАЛЬНЫЙ СЧЁТ",
                "2:1",
                "Вымышленный результат",
                "В нашей демонстрации хозяева победили со счётом два один.",
            ),
            VideoScene(
                "ТРИ ГОЛА",
                "3",
                "Данные полностью вымышлены",
                "Всего в тестовом матче было забито три гола.",
            ),
            VideoScene(
                "MAGICSCORE",
                "Футбол\nв цифрах",
                "Magicscore.pro",
                "Полный разбор футбольных матчей на Магикскор.",
            ),
        ),
    )
    root = Path(".github-content-preview").resolve()
    result = render_premium_story(story, output_root=root, visual_only=True)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
