from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from yoga_watch_universe import load_market_watch_universe


class ThsSelfSelectedUniverseTest(unittest.TestCase):
    def test_loads_ths_self_selected_watchlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            track = root / "track"
            track.mkdir()
            (track / "ths_self_selected_watchlist.json").write_text(
                json.dumps(
                    {
                        "items": [
                            {"code": "603920", "name": "世运电路"},
                            {"code": "300265", "name": "通光线缆"},
                            {"code": "603920", "name": "世运电路"},
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            rows = load_market_watch_universe(root, "20260604")

        self.assertEqual(2, len(rows))
        first = rows[0]
        self.assertEqual("603920.SH", first["ts_code"])
        self.assertEqual("ths_self_selected", first["source_family"])
        self.assertEqual("market_watch", first["role"])
        self.assertFalse(bool(first["manual_action_allowed"]))
        self.assertIn("TATA watch only", first["note"])


if __name__ == "__main__":
    unittest.main()
