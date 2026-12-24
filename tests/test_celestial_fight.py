import unittest

from nullscape_detector.log_parser import identifies_celestial_fight_start


class CelestialFightDetectionTests(unittest.TestCase):
    def test_detects_final_dialogue_with_variable_lua_table_pointer(self):
        line = (
            "2026-12-24T21:48:47.541Z,16017.541992,9f70,6,Info "
            "[FLog::CreatorOutput] table: 0xfa0015df9afa7e75 "
            "YOU SHALL WILT IN THIS DANCE WITH ME."
        )
        self.assertTrue(identifies_celestial_fight_start(line))

    def test_dialogue_matching_is_case_insensitive(self):
        line = "[FLog::CreatorOutput] table: 0x123 this is our mutual hell. you shall wilt in this dance with me."
        self.assertTrue(identifies_celestial_fight_start(line))

    def test_does_not_match_other_celestial_dialogue(self):
        line = "[FLog::CreatorOutput] table: 0x123 YOU SHALL WILT IN THIS DANCE."
        self.assertFalse(identifies_celestial_fight_start(line))

    def test_ignores_other_log_categories(self):
        line = "[FLog::CreatorWarning] YOU SHALL WILT IN THIS DANCE WITH ME."
        self.assertFalse(identifies_celestial_fight_start(line))

    def test_ignores_non_creator_output_and_unrelated_chatter(self):
        self.assertFalse(identifies_celestial_fight_start("YOU SHALL WILT IN THIS DANCE WITH ME."))
        self.assertFalse(identifies_celestial_fight_start("[FLog::CreatorOutput] Stop spectating"))


if __name__ == "__main__":
    unittest.main()
