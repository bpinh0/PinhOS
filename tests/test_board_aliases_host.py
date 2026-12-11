import os
import sys
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from boards import BOARD_ALIASES, PUBLIC_BOARD_IDS, create_board, detect_board_profile, resolve_board_id
from core.ota import format_release_notes
from core.sandbox import is_app_target_compatible


class TestPublicBoardAliasCompatibility(unittest.TestCase):
    def test_public_and_legacy_ids_resolve_identically(self):
        pairs = (
            ("rp2350-320x320", "picocalc"),
            ("esp32s3-240x135", "cardputer_adv"),
            ("cm5-handheld", "uconsole"),
        )
        for public_id, legacy_id in pairs:
            self.assertEqual(resolve_board_id(public_id), legacy_id)
            self.assertEqual(resolve_board_id(legacy_id), legacy_id)
            self.assertEqual(PUBLIC_BOARD_IDS[legacy_id], public_id)
            self.assertEqual(BOARD_ALIASES[public_id], legacy_id)

    def test_create_board_resolves_old_and_new_ids_to_same_class(self):
        with patch("boards.uconsole.UConsoleBoard", return_value="uconsole_inst") as mock_u:
            self.assertEqual(create_board("cm5-handheld"), "uconsole_inst")
            self.assertEqual(create_board("uconsole"), "uconsole_inst")
            self.assertEqual(mock_u.call_count, 2)

        with patch("boards.cardputer_adv.CardputerAdvBoard", return_value="esp_inst") as mock_c:
            self.assertEqual(create_board("esp32s3-240x135"), "esp_inst")
            self.assertEqual(create_board("cardputer_adv"), "esp_inst")
            self.assertEqual(mock_c.call_count, 2)

        with patch("boards.picocalc.PicoCalcBoard", return_value="rp2_inst") as mock_p:
            self.assertEqual(create_board("rp2350-320x320"), "rp2_inst")
            self.assertEqual(create_board("picocalc"), "rp2_inst")
            self.assertEqual(mock_p.call_count, 2)

    def test_detect_board_profile_normalizes_env_public_alias(self):
        with patch.dict(os.environ, {"PINHOS_BOARD": "esp32s3-240x135"}):
            self.assertEqual(detect_board_profile(), "cardputer_adv")
        with patch.dict(os.environ, {"PINHOS_BOARD": "cm5-handheld"}):
            self.assertEqual(detect_board_profile(), "uconsole")
        with patch.dict(os.environ, {"PINHOS_BOARD": "rp2350-320x320"}):
            self.assertEqual(detect_board_profile(), "picocalc")

    def test_ota_release_notes_accept_legacy_and_public_ids(self):
        manifest = {
            "release_notes": {
                "common": ["Common fix"],
                "picocalc": ["RP2350 note"],
                "cardputer_adv": ["ESP32-S3 note"],
                "uconsole": ["CM5 note"],
            }
        }
        self.assertEqual(
            format_release_notes(manifest, board_id="rp2350-320x320"),
            format_release_notes(manifest, board_id="picocalc"),
        )
        self.assertEqual(
            format_release_notes(manifest, board_id="esp32s3-240x135"),
            format_release_notes(manifest, board_id="cardputer_adv"),
        )
        self.assertEqual(
            format_release_notes(manifest, board_id="cm5-handheld"),
            format_release_notes(manifest, board_id="uconsole"),
        )
        self.assertIn("- RP2350 note", format_release_notes(manifest, board_id="rp2350-320x320"))

    def test_sandbox_target_compatibility_accepts_legacy_and_public_ids(self):
        self.assertTrue(is_app_target_compatible({"targets": ["rp2350-320x320"]}, board_id="picocalc"))
        self.assertTrue(is_app_target_compatible({"targets": ["picocalc"]}, board_id="rp2350-320x320"))
        self.assertTrue(is_app_target_compatible({"targets": ["esp32s3-240x135"]}, board_id="cardputer_adv"))
        self.assertTrue(is_app_target_compatible({"targets": ["cm5-handheld"]}, board_id="uconsole", is_linux=True))
        self.assertFalse(is_app_target_compatible({"targets": ["esp32s3-240x135"]}, board_id="rp2350-320x320"))


if __name__ == "__main__":
    unittest.main()
