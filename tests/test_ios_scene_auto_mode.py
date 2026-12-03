"""iOS auto render mode must attach a Metal scene target (parity with Android)."""
from __future__ import annotations

import unittest


class IOSSceneAutoModeTests(unittest.TestCase):
    def test_auto_and_scene_attach_scene_target_matrix_does_not(self) -> None:
        from luvatrix_core.platform.ios.runner import ios_should_attach_scene_target

        self.assertTrue(ios_should_attach_scene_target("auto"))
        self.assertTrue(ios_should_attach_scene_target("scene"))
        self.assertTrue(ios_should_attach_scene_target("AUTO"))
        self.assertFalse(ios_should_attach_scene_target("matrix"))
        self.assertFalse(ios_should_attach_scene_target("ui"))

    def test_run_loop_gates_scene_target_on_helper(self) -> None:
        """Guard against regressing to ``render_mode == \"scene\"`` only."""
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[1]
            / "luvatrix_core"
            / "platform"
            / "ios"
            / "runner.py"
        ).read_text(encoding="utf-8")
        self.assertIn("ios_should_attach_scene_target(render_mode)", source)
        # Exact-equality gate is the bug that forced matrix/ALL-CAPS text.
        self.assertNotIn("if render_mode == \"scene\"", source)


if __name__ == "__main__":
    unittest.main()
