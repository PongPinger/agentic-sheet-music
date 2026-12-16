"""Barbershop (TTBB) music theory linter powered by LilyPond + music21.

Usage:
    uv run python linter/barbershop_lint.py scores/aura-lee.ly
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from music21 import chord, converter, harmony, note, pitch

# BHS TTBB concert pitch ranges (MIDI note numbers)
VOICE_RANGES: dict[str, tuple[str, str]] = {
    "Tenor": ("E3", "E5"),
    "Lead": ("C3", "D5"),
    "Baritone": ("A2", "Eb4"),
    "Bass": ("F2", "Eb4"),
}

PART_ORDER = ["Tenor", "Lead", "Baritone", "Bass"]

# Pitch-class sets (relative to root 0) considered barbershop dominant chords
DOM7_SETS = {
    frozenset({0, 4, 7, 10}),  # full dominant 7th
    frozenset({0, 4, 10}),     # dominant 7th (no 5th)
    frozenset({0, 2, 4, 10}),  # dominant 9th (no 5th)
    frozenset({0, 2, 4, 7, 10}),
}


@dataclass
class Issue:
    severity: str  # "ERROR" | "WARN"
    rule: str
    location: str
    message: str


def find_lilypond() -> str:
    lp_226 = Path(
        r"C:\Users\jobst\AppData\Local\Microsoft\WinGet\Packages"
        r"\LilyPond.LilyPond_Microsoft.Winget.Source_8wekyb3d8bbwe"
        r"\lilypond-2.26.0\bin\lilypond.exe"
    )
    if lp_226.exists():
        return str(lp_226)
    found = shutil.which("lilypond")
    if found:
        return found
    raise FileNotFoundError("lilypond executable not found")


def compile_lilypond(ly_path: Path, out_dir: Path) -> tuple[Path, list[Issue]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    out_prefix = out_dir / ly_path.stem
    cmd = [find_lilypond(), "-o", str(out_prefix), str(ly_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True)

    issues: list[Issue] = []
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    for line in combined.splitlines():
        lower = line.lower()
        if "error:" in lower or "fatal error" in lower:
            issues.append(Issue("ERROR", "lilypond-compile", str(ly_path.name), line.strip()))
        elif "warning:" in lower:
            issues.append(Issue("WARN", "lilypond-compile", str(ly_path.name), line.strip()))

    if proc.returncode != 0 and not any(i.severity == "ERROR" for i in issues):
        issues.append(
            Issue("ERROR", "lilypond-compile", str(ly_path.name), f"lilypond exited with {proc.returncode}")
        )

    midi_path = out_prefix.with_suffix(".mid")
    if not midi_path.exists():
        midi_path = out_prefix.with_suffix(".midi")
    return midi_path, issues


def is_barbershop_dom7(pitches: list[pitch.Pitch]) -> bool:
    pcs = {p.pitchClass for p in pitches}
    for root_pc in pcs:
        normalized = frozenset((pc - root_pc) % 12 for pc in pcs)
        if normalized in DOM7_SETS:
            return True
    return False


def format_loc(offset: float, beats_per_measure: float = 4.0) -> str:
    measure = int(offset // beats_per_measure) + 1
    beat = (offset % beats_per_measure) + 1.0
    if beat.is_integer():
        return f"m.{measure} b.{int(beat)}"
    return f"m.{measure} b.{beat:.2f}"


def lint_midi(midi_path: Path) -> tuple[list[Issue], dict[str, object]]:
    score = converter.parse(str(midi_path))
    parts = list(score.parts)
    issues: list[Issue] = []

    if len(parts) != 4:
        issues.append(
            Issue("ERROR", "part-count", midi_path.name, f"Expected 4 TTBB parts, found {len(parts)}")
        )
        return issues, {}

    # Map parts by name if present, else fall back to standard order
    part_map: dict[str, object] = {}
    for idx, part in enumerate(parts):
        name = part.partName or PART_ORDER[idx]
        matched = next((p for p in PART_ORDER if p.lower() in name.lower()), PART_ORDER[idx])
        part_map[matched] = part

    # 1. Range, melody span, and melodic leap checks
    for voice_name in PART_ORDER:
        part = part_map[voice_name]
        lo_str, hi_str = VOICE_RANGES[voice_name]
        lo_midi = pitch.Pitch(lo_str).midi
        hi_midi = pitch.Pitch(hi_str).midi

        notes_list = [n for n in part.flatten().notes if isinstance(n, note.Note)]
        if not notes_list:
            issues.append(Issue("ERROR", "empty-part", voice_name, "Part has no notes"))
            continue

        min_n = min(notes_list, key=lambda n: n.pitch.midi)
        max_n = max(notes_list, key=lambda n: n.pitch.midi)

        for n in notes_list:
            loc = f"{voice_name} {format_loc(float(n.offset))}"
            if n.pitch.midi < lo_midi or n.pitch.midi > hi_midi:
                issues.append(
                    Issue(
                        "ERROR",
                        "voice-range",
                        loc,
                        f"{n.pitch.nameWithOctave} outside {voice_name} range ({lo_str}-{hi_str})",
                    )
                )

        if voice_name == "Lead":
            span = max_n.pitch.midi - min_n.pitch.midi
            if span > 16:
                issues.append(
                    Issue(
                        "WARN",
                        "melody-span",
                        "Lead",
                        f"Melody spans {span} semitones ({min_n.pitch.nameWithOctave}-{max_n.pitch.nameWithOctave}); BHS recommends <= 16 (a 10th)",
                    )
                )

        # Melodic leaps
        for prev_n, curr_n in zip(notes_list, notes_list[1:]):
            leap = abs(curr_n.pitch.midi - prev_n.pitch.midi)
            loc = f"{voice_name} {format_loc(float(curr_n.offset))}"
            if leap > 12:
                issues.append(
                    Issue(
                        "WARN",
                        "melodic-leap",
                        loc,
                        f"Large leap of {leap} semitones ({prev_n.pitch.nameWithOctave} -> {curr_n.pitch.nameWithOctave})",
                    )
                )
            elif leap == 6 and voice_name in {"Tenor", "Baritone"}:
                issues.append(
                    Issue(
                        "WARN",
                        "tritone-leap",
                        loc,
                        f"Tritone leap ({prev_n.pitch.nameWithOctave} -> {curr_n.pitch.nameWithOctave})",
                    )
                )

    # 2. Vertical slice analysis (chords, voicing, spacing, clashes)
    # Build lookup of sounding pitch per voice at each unique note onset
    onsets: set[float] = set()
    voice_events: dict[str, list[tuple[float, float, pitch.Pitch]]] = {}
    for voice_name in PART_ORDER:
        events: list[tuple[float, float, pitch.Pitch]] = []
        for n in part_map[voice_name].flatten().notes:
            if isinstance(n, note.Note):
                start = round(float(n.offset), 4)
                end = round(float(n.offset + n.quarterLength), 4)
                events.append((start, end, n.pitch))
                onsets.add(start)
        voice_events[voice_name] = events

    sorted_onsets = sorted(onsets)
    total_chords = 0
    dom7_chords = 0
    bari_crossings = 0
    chord_timeline: list[tuple[str, str, list[str]]] = []
    last_chord_voices: dict[str, pitch.Pitch] | None = None

    for onset in sorted_onsets:
        active: dict[str, pitch.Pitch] = {}
        for voice_name in PART_ORDER:
            for start, end, p in voice_events[voice_name]:
                if start <= onset < end:
                    active[voice_name] = p
                    break

        if len(active) < 4:
            continue

        total_chords += 1
        last_chord_voices = active
        loc = format_loc(onset)

        t_p = active["Tenor"]
        l_p = active["Lead"]
        br_p = active["Baritone"]
        bs_p = active["Bass"]

        # Voice order checks
        if t_p.midi < l_p.midi:
            issues.append(
                Issue(
                    "ERROR",
                    "tenor-above-lead",
                    loc,
                    f"Tenor ({t_p.nameWithOctave}) dropped below Lead ({l_p.nameWithOctave})",
                )
            )
        if bs_p.midi > br_p.midi or bs_p.midi > l_p.midi:
            issues.append(
                Issue(
                    "ERROR",
                    "bass-lowest",
                    loc,
                    f"Bass ({bs_p.nameWithOctave}) is not the lowest voice",
                )
            )
        if br_p.midi > t_p.midi:
            issues.append(
                Issue(
                    "WARN",
                    "baritone-below-tenor",
                    loc,
                    f"Baritone ({br_p.nameWithOctave}) crossed above Tenor ({t_p.nameWithOctave})",
                )
            )
        if br_p.midi > l_p.midi:
            bari_crossings += 1

        # Close harmony spacing for upper 3 voices
        upper_midis = [t_p.midi, l_p.midi, br_p.midi]
        upper_span = max(upper_midis) - min(upper_midis)
        if upper_span > 16:
            issues.append(
                Issue(
                    "WARN",
                    "close-spacing",
                    loc,
                    f"Upper 3 voices span {upper_span} semitones (> 16 / minor 10th)",
                )
            )

        # Minor-2nd clash check between adjacent sounding pitches
        sorted_pitches = sorted(active.values(), key=lambda p: p.midi)
        for low_p, high_p in zip(sorted_pitches, sorted_pitches[1:]):
            if high_p.midi - low_p.midi == 1:
                issues.append(
                    Issue(
                        "ERROR",
                        "minor-second-clash",
                        loc,
                        f"Minor 2nd clash between {low_p.nameWithOctave} and {high_p.nameWithOctave}",
                    )
                )

        # Chord classification
        ch = chord.Chord(sorted_pitches)
        is_dom = is_barbershop_dom7(sorted_pitches)
        if is_dom:
            dom7_chords += 1

        try:
            symbol = harmony.chordSymbolFigureFromChord(ch)
        except Exception:
            symbol = ch.pitchedCommonName
        chord_timeline.append(
            (loc, symbol, [bs_p.nameWithOctave, br_p.nameWithOctave, l_p.nameWithOctave, t_p.nameWithOctave])
        )

    # 3. Song-level barbershop metrics
    dom7_ratio = (dom7_chords / total_chords) if total_chords else 0.0
    if total_chords > 0 and dom7_ratio < 0.33:
        issues.append(
            Issue(
                "WARN",
                "dom7-ratio",
                "Score",
                f"Dominant 7th/9th ratio is {dom7_ratio:.0%} ({dom7_chords}/{total_chords}); BHS target is >= 33%",
            )
        )

    # 4. Final cadence check: root in bass
    if last_chord_voices is not None:
        final_pitches = sorted(last_chord_voices.values(), key=lambda p: p.midi)
        final_ch = chord.Chord(final_pitches)
        if final_ch.root().pitchClass != last_chord_voices["Bass"].pitchClass:
            issues.append(
                Issue(
                    "ERROR",
                    "final-cadence-root",
                    "Final chord",
                    f"Bass ({last_chord_voices['Bass'].nameWithOctave}) is not the root ({final_ch.root().name})",
                )
            )

    stats = {
        "total_chords": total_chords,
        "dom7_chords": dom7_chords,
        "dom7_ratio": dom7_ratio,
        "bari_crossings": bari_crossings,
        "timeline": chord_timeline,
    }
    return issues, stats


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    verbose = "-v" in sys.argv[1:] or "--verbose" in sys.argv[1:]
    if not args:
        print("Usage: barbershop_lint.py [-v|--verbose] <score.ly|score.midi>")
        return 2

    target = Path(args[0]).resolve()
    all_issues: list[Issue] = []

    if target.suffix == ".ly":
        out_dir = target.parent.parent / "build"
        midi_path, compile_issues = compile_lilypond(target, out_dir)
        all_issues.extend(compile_issues)
        if not midi_path.exists():
            for issue in all_issues:
                print(f"[{issue.severity}] {issue.rule} ({issue.location}): {issue.message}")
            return 1
    else:
        midi_path = target

    lint_issues, stats = lint_midi(midi_path)
    all_issues.extend(lint_issues)

    print(f"=== Barbershop Lint: {target.name} ===")
    if stats:
        print(
            f"Chords: {stats['total_chords']} | "
            f"Barbershop 7th/9th: {stats['dom7_chords']} ({stats['dom7_ratio']:.0%}) | "
            f"Bari-over-Lead crossings: {stats['bari_crossings']}"
        )
        if verbose:
            print("\nChord timeline (Bass / Bari / Lead / Tenor):")
            for loc, sym, voices in stats["timeline"]:
                print(f"  {loc:10s} | {sym:18s} | {' '.join(voices)}")

    errors = [i for i in all_issues if i.severity == "ERROR"]
    warns = [i for i in all_issues if i.severity == "WARN"]

    if all_issues:
        print()
        for i in all_issues:
            print(f"[{i.severity}] {i.rule} ({i.location}): {i.message}")
    else:
        print("\nPASS: 0 errors, 0 warnings")

    print(f"\nSummary: {len(errors)} error(s), {len(warns)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
