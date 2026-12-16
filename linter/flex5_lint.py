"""Flex 5 Brass Quintet music theory and playability linter (LilyPond + music21).

Usage:
    uv run python linter/flex5_lint.py scores/flex-song-quintet.ly
    uv run python linter/flex5_lint.py -v --reference scores/flex-song.ly scores/flex-song-quintet.ly
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from music21 import chord, converter, harmony, meter, note, pitch

PART_ORDER = ["Trumpet 1", "Trumpet 2", "Horn", "Trombone", "Tuba"]

# Practical concert-pitch ranges for community / wind-band brass quintet
VOICE_RANGES: dict[str, tuple[str, str]] = {
    "Trumpet 1": ("F3", "F5"),
    "Trumpet 2": ("F3", "D5"),
    "Horn": ("F2", "Bb4"),
    "Trombone": ("E2", "F4"),
    "Tuba": ("E1", "C4"),
}

# Extended / advanced concert-pitch ceilings (WARN between practical and extended, ERROR above)
EXTENDED_HIGH: dict[str, str] = {
    "Trumpet 1": "G5",  # written A5 for Bb trumpet
    "Trombone": "Bb4",
}

# Classic Bb tenor trombone slide-position traps (concert MIDI pitch)
TBN_POS_1_2 = {
    34, 41, 46, 50, 53, 56, 58, 60, 62, 65,  # 1st pos partials
    33, 40, 45, 49, 52, 55, 57, 59, 61, 64,  # 2nd pos partials (excl. E2 which is 7th)
} - {40, 41}
TBN_POS_6_7 = {40, 41, 47, 48}  # E2 (7th), F2 (6th), B2 (7th), C3 (6th)

# Sharp-heavy concert keys (> 1 sharp) less idiomatic for brass
SHARP_HEAVY_KEYS = {
    ("d", "major"), ("a", "major"), ("e", "major"), ("b", "major"), ("fis", "major"), ("cis", "major"),
    ("b", "minor"), ("fis", "minor"), ("cis", "minor"), ("gis", "minor"), ("dis", "minor"),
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
            issues.append(Issue("ERROR", "lilypond-compile", ly_path.name, line.strip()))
        elif "warning:" in lower:
            issues.append(Issue("WARN", "lilypond-compile", ly_path.name, line.strip()))

    if proc.returncode != 0 and not any(i.severity == "ERROR" for i in issues):
        issues.append(
            Issue("ERROR", "lilypond-compile", ly_path.name, f"lilypond exited with {proc.returncode}")
        )

    midi_path = out_prefix.with_suffix(".mid")
    if not midi_path.exists():
        midi_path = out_prefix.with_suffix(".midi")
    return midi_path, issues


def build_measure_map(score: object) -> list[tuple[float, float, int]]:
    """Return list of (start_offset, end_offset, measure_number) handling time signature changes."""
    ts_list = sorted(
        score.parts[0].flatten().getElementsByClass(meter.TimeSignature),
        key=lambda ts: float(ts.offset),
    )
    total_len = float(score.highestTime) + 16.0
    if not ts_list:
        ts_points = [(0.0, 4.0)]
    else:
        ts_points = []
        for ts in ts_list:
            off = round(float(ts.offset), 4)
            bar_len = float(ts.barDuration.quarterLength)
            if ts_points and abs(ts_points[-1][0] - off) < 1e-3:
                ts_points[-1] = (off, bar_len)
            else:
                ts_points.append((off, bar_len))
        if ts_points[0][0] > 1e-3:
            ts_points.insert(0, (0.0, 4.0))

    measures: list[tuple[float, float, int]] = []
    m_num = 1
    for idx, (seg_start, bar_len) in enumerate(ts_points):
        seg_end = ts_points[idx + 1][0] if idx + 1 < len(ts_points) else total_len
        pos = seg_start
        while pos < seg_end - 1e-4:
            next_pos = min(pos + bar_len, seg_end)
            measures.append((round(pos, 4), round(next_pos, 4), m_num))
            m_num += 1
            pos = next_pos
    return measures


def format_loc(
    offset: float,
    measures: list[tuple[float, float, int]] | None = None,
    beats_per_measure: float = 4.0,
) -> str:
    if measures:
        for start, end, m_num in measures:
            if start - 1e-4 <= offset < end - 1e-4:
                beat = (offset - start) + 1.0
                if abs(beat - round(beat)) < 1e-3:
                    return f"m.{m_num} b.{int(round(beat))}"
                return f"m.{m_num} b.{beat:.2f}"
    measure = int(offset // beats_per_measure) + 1
    beat = (offset % beats_per_measure) + 1.0
    if abs(beat - round(beat)) < 1e-3:
        return f"m.{measure} b.{int(round(beat))}"
    return f"m.{measure} b.{beat:.2f}"


def check_ly_key(ly_path: Path) -> list[Issue]:
    text = ly_path.read_text(encoding="utf-8")
    issues: list[Issue] = []
    match = re.search(r"\\key\s+([a-z]+)\s+\\(major|minor)", text)
    if match:
        tonic, mode = match.group(1), match.group(2)
        if (tonic, mode) in SHARP_HEAVY_KEYS:
            issues.append(
                Issue(
                    "WARN",
                    "brass-friendly-key",
                    ly_path.name,
                    f"Concert key {tonic} {mode} has > 1 sharp; flat keys (Bb, Eb, F, Ab) suit brass better",
                )
            )
    return issues


def match_part_name(name: str, fallback: str) -> str:
    low = name.lower()
    if "trumpet 1" in low or "tpt 1" in low or "trompete 1" in low:
        return "Trumpet 1"
    if "trumpet 2" in low or "tpt 2" in low or "trompete 2" in low:
        return "Trumpet 2"
    if "horn" in low or "hn" in low:
        return "Horn"
    if "trombone" in low or "tbn" in low or "posaune" in low:
        return "Trombone"
    if "tuba" in low or "tba" in low:
        return "Tuba"
    return fallback


def lint_midi(
    midi_path: Path,
    ref_midi_path: Path | None = None,
) -> tuple[list[Issue], dict[str, object]]:
    score = converter.parse(str(midi_path))
    parts = list(score.parts)
    issues: list[Issue] = []

    if len(parts) != 5:
        issues.append(
            Issue("ERROR", "part-count", midi_path.name, f"Expected 5 brass quintet parts, found {len(parts)}")
        )
        return issues, {}

    part_map: dict[str, object] = {}
    for idx, part in enumerate(parts):
        name = part.partName or PART_ORDER[idx]
        matched = match_part_name(name, PART_ORDER[idx])
        part_map[matched] = part

    measures = build_measure_map(score)

    # Extract per-voice note events: (start, end, duration, pitch)
    voice_events: dict[str, list[tuple[float, float, float, pitch.Pitch]]] = {}
    all_boundaries: set[float] = set()

    for voice_name in PART_ORDER:
        part = part_map[voice_name]
        lo_str, hi_str = VOICE_RANGES[voice_name]
        lo_midi = pitch.Pitch(lo_str).midi
        hi_midi = pitch.Pitch(hi_str).midi
        ext_hi_str = EXTENDED_HIGH.get(voice_name)
        ext_hi_midi = pitch.Pitch(ext_hi_str).midi if ext_hi_str else hi_midi

        notes_list = [n for n in part.flatten().notes if isinstance(n, note.Note)]
        if not notes_list:
            issues.append(Issue("ERROR", "empty-part", voice_name, "Part has no notes"))
            voice_events[voice_name] = []
            continue

        events: list[tuple[float, float, float, pitch.Pitch]] = []
        for n in notes_list:
            start = round(float(n.offset), 4)
            dur = round(float(n.quarterLength), 4)
            end = round(start + dur, 4)
            events.append((start, end, dur, n.pitch))
            all_boundaries.add(start)
            all_boundaries.add(end)

            # Tier 1: Instrument range check (WARN in extended range, ERROR outside)
            if n.pitch.midi < lo_midi or n.pitch.midi > ext_hi_midi:
                issues.append(
                    Issue(
                        "ERROR",
                        "instrument-range",
                        f"{voice_name} {format_loc(start, measures)}",
                        f"{n.pitch.nameWithOctave} outside {voice_name} range ({lo_str}-{ext_hi_str or hi_str})",
                    )
                )
            elif n.pitch.midi > hi_midi:
                issues.append(
                    Issue(
                        "WARN",
                        "instrument-range-high",
                        f"{voice_name} {format_loc(start, measures)}",
                        f"{n.pitch.nameWithOctave} above community {voice_name} ceiling {hi_str} (within extended ceiling {ext_hi_str})",
                    )
                )

        voice_events[voice_name] = events

        # Tier 2: Endurance (consecutive sounding stretch without a rest >= 0.5 beats)
        run_start = events[0][0]
        run_end = events[0][1]
        max_run = run_end - run_start
        max_run_start = run_start
        for start, end, _dur, _p in events[1:]:
            if start - run_end < 0.5:
                run_end = max(run_end, end)
            else:
                if run_end - run_start > max_run:
                    max_run = run_end - run_start
                    max_run_start = run_start
                run_start = start
                run_end = end
        if run_end - run_start > max_run:
            max_run = run_end - run_start
            max_run_start = run_start

        if max_run > 40.0:  # > 10 bars without a half-beat breath rest
            issues.append(
                Issue(
                    "WARN",
                    "brass-endurance",
                    f"{voice_name} {format_loc(max_run_start, measures)}",
                    f"Plays {max_run / 4.0:.1f} consecutive bars without a rest (>= 0.5 beats)",
                )
            )

        # Tier 2: High-register fatigue for Trumpet 1 (> D5) and Horn (> G4)
        high_thresh = {"Trumpet 1": pitch.Pitch("D5").midi, "Horn": pitch.Pitch("G4").midi}.get(voice_name)
        if high_thresh is not None:
            hi_run = 0.0
            hi_start = 0.0
            prev_end = -999.0
            for start, end, dur, p in events:
                if p.midi > high_thresh:
                    if start - prev_end < 0.5:
                        hi_run += dur
                    else:
                        hi_run = dur
                        hi_start = start
                    prev_end = end
                    if hi_run > 8.0:
                        issues.append(
                            Issue(
                                "WARN",
                                "high-register-fatigue",
                                f"{voice_name} {format_loc(hi_start, measures)}",
                                f"Sustained high register (> {'D5' if voice_name == 'Trumpet 1' else 'G4'}) for {hi_run / 4.0:.1f} bars",
                            )
                        )
                        hi_run = -999.0  # report once per stretch
                else:
                    hi_run = 0.0

        # Tier 2: Melodic lip leaps & Trombone slide jumps
        for (s1, e1, d1, p1), (s2, _e2, d2, p2) in zip(events, events[1:]):
            gap = s2 - e1
            leap = abs(p2.midi - p1.midi)
            loc = f"{voice_name} {format_loc(s2, measures)}"

            if voice_name in {"Trumpet 1", "Trumpet 2", "Horn"} and gap <= 0.05:
                if leap > 12:
                    issues.append(
                        Issue(
                            "WARN",
                            "wide-lip-leap",
                            loc,
                            f"Leap > octave ({p1.nameWithOctave} -> {p2.nameWithOctave}, {leap} semitones)",
                        )
                    )
                elif leap >= 9 and d1 <= 1.0:
                    issues.append(
                        Issue(
                            "WARN",
                            "wide-lip-leap",
                            loc,
                            f"Fast wide leap ({p1.nameWithOctave} -> {p2.nameWithOctave}, {leap} semitones)",
                        )
                    )

            if voice_name == "Trombone" and gap <= 0.25 and (d1 <= 0.5 or d2 <= 0.5) and leap >= 5:
                far_jump = (p1.midi in TBN_POS_1_2 and p2.midi in TBN_POS_6_7) or (
                    p2.midi in TBN_POS_1_2 and p1.midi in TBN_POS_6_7
                )
                if far_jump:
                    issues.append(
                        Issue(
                            "WARN",
                            "trombone-slide-jump",
                            loc,
                            f"Fast wide slide jump ({p1.nameWithOctave} -> {p2.nameWithOctave})",
                        )
                    )

    # Vertical slice analysis across all time intervals
    sorted_bounds = sorted(all_boundaries)
    total_active_beats = 0.0
    tutti_beats = 0.0
    voice_counts: dict[int, float] = {i: 0.0 for i in range(1, 6)}
    chord_timeline: list[tuple[str, str, list[str]]] = []
    last_chord_active: dict[str, pitch.Pitch] | None = None

    c4_midi = pitch.Pitch("C4").midi
    f3_midi = pitch.Pitch("F3").midi
    c3_midi = pitch.Pitch("C3").midi
    g4_midi = pitch.Pitch("G4").midi

    for start, end in zip(sorted_bounds, sorted_bounds[1:]):
        dur = end - start
        if dur <= 1e-4:
            continue
        mid = start + dur * 0.5

        active: dict[str, pitch.Pitch] = {}
        for voice_name in PART_ORDER:
            for s, e, _d, p in voice_events[voice_name]:
                if s <= mid < e:
                    active[voice_name] = p
                    break

        if not active:
            continue

        total_active_beats += dur
        voice_counts[len(active)] = voice_counts.get(len(active), 0.0) + dur
        if len(active) == 5:
            tutti_beats += dur

        loc = format_loc(start, measures)
        sorted_items = sorted(active.items(), key=lambda kv: kv[1].midi)
        sorted_pitches = [kv[1] for kv in sorted_items]

        # Tier 1: Tuba must be lowest voice when playing
        if "Tuba" in active:
            tba_p = active["Tuba"]
            for v_name, p in active.items():
                if v_name != "Tuba" and p.midi < tba_p.midi:
                    issues.append(
                        Issue(
                            "ERROR",
                            "tuba-lowest",
                            loc,
                            f"{v_name} ({p.nameWithOctave}) dropped below Tuba ({tba_p.nameWithOctave})",
                        )
                    )

        # Tier 1: Low-interval limits on adjacent sounding voices
        for (v_lo, p_lo), (v_hi, p_hi) in zip(sorted_items, sorted_items[1:]):
            diff = p_hi.midi - p_lo.midi
            if diff in {1, 2} and p_lo.midi < c4_midi:
                issues.append(
                    Issue(
                        "ERROR",
                        "low-interval-limit",
                        loc,
                        f"Muddy 2nd below C4: {v_lo} {p_lo.nameWithOctave} / {v_hi} {p_hi.nameWithOctave}",
                    )
                )
            elif diff in {3, 4} and p_lo.midi < f3_midi:
                issues.append(
                    Issue(
                        "ERROR",
                        "low-interval-limit",
                        loc,
                        f"Muddy 3rd below F3: {v_lo} {p_lo.nameWithOctave} / {v_hi} {p_hi.nameWithOctave}",
                    )
                )
            elif diff == 1:
                issues.append(
                    Issue(
                        "WARN",
                        "minor-second-clash",
                        loc,
                        f"Minor 2nd clash: {v_lo} {p_lo.nameWithOctave} / {v_hi} {p_hi.nameWithOctave}",
                    )
                )

        # Tier 1/2: Tuba-Trombone spacing
        if "Tuba" in active and "Trombone" in active:
            tba_p = active["Tuba"]
            tbn_p = active["Trombone"]
            tb_gap = tbn_p.midi - tba_p.midi
            if 0 < tb_gap in {5, 6} and tba_p.midi < c3_midi:
                issues.append(
                    Issue(
                        "WARN",
                        "tuba-trombone-spacing",
                        loc,
                        f"Tight Tuba-Trombone interval ({tb_gap} st): {tba_p.nameWithOctave} / {tbn_p.nameWithOctave}",
                    )
                )

        # Tier 3: Don't bury the Horn
        if "Horn" in active and "Trumpet 2" in active and "Trombone" in active:
            hn_p = active["Horn"]
            if c4_midi <= hn_p.midi <= g4_midi:
                t2_dist = abs(active["Trumpet 2"].midi - hn_p.midi)
                tb_dist = abs(active["Trombone"].midi - hn_p.midi)
                if 0 < t2_dist <= 3 and 0 < tb_dist <= 3:
                    issues.append(
                        Issue(
                            "WARN",
                            "horn-buried",
                            loc,
                            f"Horn ({hn_p.nameWithOctave}) tightly crowded by Tpt 2 ({active['Trumpet 2'].nameWithOctave}) and Tbn ({active['Trombone'].nameWithOctave})",
                        )
                    )

        # Record chord timeline on note-onset slices with >= 3 voices
        if len(active) >= 3:
            last_chord_active = active
            ch = chord.Chord(sorted_pitches)
            try:
                symbol = harmony.chordSymbolFigureFromChord(ch)
            except Exception:
                symbol = ch.pitchedCommonName
            voice_str = [active[v].nameWithOctave if v in active else "-" for v in reversed(PART_ORDER)]
            if not chord_timeline or chord_timeline[-1][2] != voice_str:
                chord_timeline.append((loc, symbol, voice_str))

    # Tier 3: Texture variety (tutti ratio <= 75%)
    tutti_ratio = (tutti_beats / total_active_beats) if total_active_beats > 0 else 0.0
    if total_active_beats > 0 and tutti_ratio > 0.75:
        issues.append(
            Issue(
                "WARN",
                "texture-variety",
                "Score",
                f"Tutti (all 5 voices) is {tutti_ratio:.0%} of active music; target <= 75% for contrast",
            )
        )

    # Tier 1: Final cadence root in Tuba
    if last_chord_active and "Tuba" in last_chord_active:
        final_pitches = sorted(last_chord_active.values(), key=lambda p: p.midi)
        final_ch = chord.Chord(final_pitches)
        if final_ch.root().pitchClass != last_chord_active["Tuba"].pitchClass:
            issues.append(
                Issue(
                    "ERROR",
                    "final-cadence-root",
                    "Final chord",
                    f"Tuba ({last_chord_active['Tuba'].nameWithOctave}) is not the chord root ({final_ch.root().name})",
                )
            )

    # Tier 3: Melody fidelity & Flex 5 melody-handoff analysis against reference MIDI
    melody_matched = 0
    melody_total = 0
    melody_carriers: dict[str, int] = {}
    melody_segments: list[tuple[str, float, float, int]] = []
    if ref_midi_path is not None and ref_midi_path.exists():
        ref_score = converter.parse(str(ref_midi_path))
        ref_notes = [n for n in ref_score.flatten().notes if isinstance(n, note.Note)]
        melody_total = len(ref_notes)

        # For each reference note, collect matching voices (exact pitch or +-1 octave handoff)
        note_candidates: list[list[tuple[str, int]]] = []
        for rn in ref_notes:
            r_start = round(float(rn.offset), 4)
            r_midi = rn.pitch.midi
            cands: list[tuple[str, int]] = []
            for v_name in PART_ORDER:
                for s, _e, _d, p in voice_events[v_name]:
                    if abs(s - r_start) <= 0.05 and abs(p.midi - r_midi) in {0, 12}:
                        cands.append((v_name, abs(p.midi - r_midi)))
                        break
            note_candidates.append(cands)
            if cands:
                melody_matched += 1
            else:
                issues.append(
                    Issue(
                        "ERROR",
                        "melody-fidelity",
                        format_loc(r_start, measures),
                        f"Reference melody note {rn.pitch.nameWithOctave} missing from quintet at {format_loc(r_start, measures)}",
                    )
                )

        # Attribute each matched note to a primary carrier using phrase continuity + run length
        def run_len(voice: str, start_idx: int) -> int:
            length = 0
            for j in range(start_idx, len(note_candidates)):
                if any(v == voice for v, _ in note_candidates[j]):
                    length += 1
                else:
                    break
            return length

        prev_carrier: str | None = None
        for idx, cands in enumerate(note_candidates):
            if not cands:
                prev_carrier = None
                continue
            cand_names = [v for v, _ in cands]
            if prev_carrier in cand_names:
                chosen = prev_carrier
            else:
                chosen = max(
                    cands,
                    key=lambda item: (run_len(item[0], idx), 1 if item[1] == 0 else 0, -PART_ORDER.index(item[0])),
                )[0]
            melody_carriers[chosen] = melody_carriers.get(chosen, 0) + 1
            r_start = round(float(ref_notes[idx].offset), 4)
            if melody_segments and melody_segments[-1][0] == chosen and prev_carrier == chosen:
                v, seg_s, _seg_e, cnt = melody_segments[-1]
                melody_segments[-1] = (v, seg_s, r_start, cnt + 1)
            else:
                melody_segments.append((chosen, r_start, r_start, 1))
            prev_carrier = chosen

        # Flex 5 rule: melody should move across at least 2 instruments
        genuine_carriers = {v for v, _s, _e, cnt in melody_segments if cnt >= 4}
        if melody_total >= 16:
            if len(genuine_carriers) < 2:
                sole = next(iter(genuine_carriers), next(iter(melody_carriers), "none"))
                issues.append(
                    Issue(
                        "WARN",
                        "melody-handoff",
                        "Score",
                        f"Melody stays in only 1 instrument ({sole}); Flex 5 arrangements should hand the melody across >= 2 instruments",
                    )
                )
            elif melody_matched >= 24 and melody_carriers:
                top_voice, top_cnt = max(melody_carriers.items(), key=lambda kv: kv[1])
                top_share = top_cnt / melody_matched
                if top_share > 0.85:
                    issues.append(
                        Issue(
                            "WARN",
                            "melody-handoff",
                            "Score",
                            f"{top_voice} carries {top_share:.0%} of the melody; share more phrases with other instruments",
                        )
                    )

    stats = {
        "total_active_beats": total_active_beats,
        "tutti_ratio": tutti_ratio,
        "voice_counts": voice_counts,
        "chord_count": len(chord_timeline),
        "timeline": chord_timeline,
        "melody_matched": melody_matched,
        "melody_total": melody_total,
        "melody_carriers": melody_carriers,
        "melody_segments": melody_segments,
        "measures": measures,
    }
    return issues, stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Flex 5 Brass Quintet Linter")
    parser.add_argument("score", help="Path to .ly or .mid score")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print chord timeline")
    parser.add_argument("--reference", help="Optional reference melody .ly or .mid for fidelity check")
    args = parser.parse_args()

    target = Path(args.score).resolve()
    out_dir = target.parent.parent / "build"
    all_issues: list[Issue] = []

    if target.suffix == ".ly":
        all_issues.extend(check_ly_key(target))
        midi_path, compile_issues = compile_lilypond(target, out_dir)
        all_issues.extend(compile_issues)
        if not midi_path.exists():
            for issue in all_issues:
                print(f"[{issue.severity}] {issue.rule} ({issue.location}): {issue.message}")
            return 1
    else:
        midi_path = target

    ref_midi: Path | None = None
    if args.reference:
        ref_path = Path(args.reference).resolve()
        if ref_path.suffix == ".ly":
            ref_midi, ref_issues = compile_lilypond(ref_path, out_dir)
            for ri in ref_issues:
                if ri.severity == "ERROR":
                    all_issues.append(ri)
        else:
            ref_midi = ref_path

    lint_issues, stats = lint_midi(midi_path, ref_midi)
    all_issues.extend(lint_issues)

    print(f"=== Flex 5 Brass Quintet Lint: {target.name} ===")
    if stats:
        summary_parts = [
            f"Chords: {stats['chord_count']}",
            f"Tutti: {stats['tutti_ratio']:.0%}",
        ]
        if stats["melody_total"]:
            carriers = ", ".join(f"{k}:{v}" for k, v in stats["melody_carriers"].items())
            summary_parts.append(
                f"Melody fidelity: {stats['melody_matched']}/{stats['melody_total']} ({carriers})"
            )
        print(" | ".join(summary_parts))

        if args.verbose and stats.get("melody_segments"):
            print("\nMelody handoffs:")
            for v_name, seg_s, seg_e, cnt in stats["melody_segments"]:
                print(
                    f"  {format_loc(seg_s, stats['measures']):10s} -> "
                    f"{format_loc(seg_e, stats['measures']):10s} | {v_name:10s} ({cnt} notes)"
                )

        if args.verbose and stats["timeline"]:
            print("\nChord timeline (Tuba / Tbn / Horn / Tpt2 / Tpt1):")
            for loc, sym, voices in stats["timeline"]:
                print(f"  {loc:10s} | {sym:20s} | {' '.join(f'{v:4s}' for v in voices)}")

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
