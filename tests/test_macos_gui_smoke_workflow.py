"""Shape guards for the macOS GUI smoke workflow (NATIVE-04 coordinator delegation).

The workflow's two gated **window** smokes — the sensor app and the baked
Figma frame app — must keep the ``--require-scene-frames`` gate AND arm
the two-shot drawable checksum (``LUVATRIX_MACOS_DRAWABLE_CHECKSUM``), so
a future edit cannot silently drop either proof from either step.

Fold-back (RUST-09): the lane also carries the rust runtime legs. The
headless rust run-app smoke keeps the ``--require-scene-frames`` gate but
does NOT arm the drawable checksum — the checksum env gates the windowed
readback paths (the ctypes-Metal target and the rust scene-gate binary),
which a headless present never runs; the headless lane's non-blank proof
is the parity + bridge suite step that follows it. The shape contract
therefore splits gated smokes by proof shape: steps arming the checksum
are window smokes (exactly two, sensor + baked frame, one arming each),
and every other gated step must name itself headless. Text-level
assertions on purpose: the workflow is YAML executed by GitHub and the
repo carries no YAML dependency, and the properties pinned here are
line-shaped. Unittest-style with no pytest imports so the module stays
deterministic-lane eligible.
"""
from __future__ import annotations

from pathlib import Path
import unittest

WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "macos-gui-smoke.yml"
GATE_FLAG = "--require-scene-frames"
CHECKSUM_ENV = 'LUVATRIX_MACOS_DRAWABLE_CHECKSUM: "1"'


def _step_blocks(text: str) -> list[tuple[str, str]]:
    """Split the workflow body into (step name, block text) pairs."""
    blocks: list[tuple[str, str]] = []
    current_name: str | None = None
    current_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if line.startswith("      - name:") or line.startswith("      - uses:"):
            if current_name is not None:
                blocks.append((current_name, "\n".join(current_lines)))
            current_name = stripped.removeprefix("- name:").removeprefix("- uses:").strip()
            current_lines = [line]
        elif current_name is not None:
            current_lines.append(line)
    if current_name is not None:
        blocks.append((current_name, "\n".join(current_lines)))
    return blocks


class MacosGuiSmokeWorkflowShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.blocks = _step_blocks(cls.text)
        cls.gated_steps = [(name, block) for name, block in cls.blocks if GATE_FLAG in block]
        cls.window_smokes = [(name, block) for name, block in cls.gated_steps if CHECKSUM_ENV in block]

    def test_the_workflow_carries_two_gated_window_smokes(self) -> None:
        blocks = self.window_smokes
        self.assertEqual(
            len(blocks), 2, f"expected the sensor + baked-frame gated window smokes, got: {[n for n, _ in blocks]}"
        )
        self.assertTrue(
            any("input_sensor_logger" in block for _name, block in blocks),
            "the sensor app smoke step must stay in the lane",
        )
        self.assertTrue(
            any("assistant_native" in block for _name, block in blocks),
            "the baked Figma frame smoke step must stay in the lane",
        )

    def test_every_gated_window_smoke_arms_the_drawable_checksum(self) -> None:
        # scene_frames alone cannot rule out a blank first present; the
        # two-shot drawable checksum is the non-blank content proof and
        # every gated window smoke step must arm it.
        for name, block in self.window_smokes:
            self.assertIn(
                CHECKSUM_ENV,
                block,
                f"gated window smoke `{name}` must set {CHECKSUM_ENV} alongside {GATE_FLAG}",
            )

    def test_the_checksum_env_is_not_duplicated_within_a_step(self) -> None:
        for name, block in self.window_smokes:
            self.assertEqual(
                block.count(CHECKSUM_ENV),
                1,
                f"gated window smoke `{name}` must arm the checksum exactly once",
            )

    def test_gated_smokes_without_the_checksum_are_headless(self) -> None:
        # Fold-back: a gated smoke that does not arm the checksum must be
        # an explicitly headless step — the checksum env gates the windowed
        # readback paths and would be dead config on a headless present
        # (the headless rust lane's non-blank proof is the parity + bridge
        # suite that follows it, not the drawable checksum).
        for name, block in self.gated_steps:
            if CHECKSUM_ENV not in block:
                self.assertIn(
                    "headless",
                    name.lower(),
                    f"gated smoke `{name}` must either arm {CHECKSUM_ENV} "
                    "(window smoke) or name itself headless",
                )


if __name__ == "__main__":
    unittest.main()