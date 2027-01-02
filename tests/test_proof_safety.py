"""Review fixes for release 2: secrets that span lines are scrubbed whole, evidence collection keeps only safe plain files,
proof history is capped per feature, and a failed evidence push does not lose the verdict."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from unittest import mock

import harness  # puts src/ on the path

from kit import appaccess, checks, errors, github, gitutil, marks, proofs, review, runner, secretguard, settings

# Built at run time so no key-shaped text sits in the repo (the secret guard blocks that, rightly).
LABEL = "RSA " + "PRIVATE KEY"
BODY = ["FAKEKEYBODYLINE%02d" % i for i in range(40)]
PEM = "\n".join(["-----BEGIN %s-----" % LABEL] + BODY + ["-----END %s-----" % LABEL])


def write(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def sample_wav():
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "uncompressed"))
        audio.writeframes(b"\x01\x00" * 16)
    return stream.getvalue()


def blue_frame(extension):
    with open(os.path.join(os.path.dirname(__file__), "fixtures", "blue." + extension), "rb") as stream:
        return stream.read()


def streaming_webm():
    """Use the same complete frame with streaming lengths for both Segment and Cluster."""
    data = bytearray(blue_frame("webm"))
    segment = data.index(b"\x18\x53\x80\x67") + 4
    cluster = data.index(b"\x1f\x43\xb6\x75") + 4
    data[segment:segment + 8] = b"\x01" + b"\xff" * 7
    data[cluster] = 0xff
    block = data.index(b"\xa3\xab\x81", cluster)
    return bytes(data), block


def empty_visual_files():
    def box(kind, payload):
        return (len(payload) + 8).to_bytes(4, "big") + kind + payload
    movie = box(b"ftyp", b"isom" + bytes(4)) + box(b"moov", b"vide") + box(b"mdat", b"x")
    return {"gif": b"GIF89a" + bytes(7) + b"," + bytes(14) + b";", "mp4": movie, "mov": movie}


class MultiLineScrubTest(unittest.TestCase):
    def test_a_multi_line_key_in_proof_output_is_redacted_whole_even_when_the_tail_cuts_its_first_line(self):
        sett = settings.load_text('feature "leaks"  proof="true"\n')
        output = "start\n" + PEM + "\n" + "\n".join("after %d" % i for i in range(3)) + "\n"
        results = proofs.run_all(sett, lambda line, label: (1, output), tempfile.mkdtemp(), [])
        shown = "\n".join(results[0]["tail"])
        self.assertNotIn("FAKEKEYBODYLINE", shown)
        self.assertNotIn("PRIVATE KEY-----", shown)
        self.assertIn("[private key]", shown)

    def test_check_results_scrub_across_lines_in_the_dict_and_the_rendered_text(self):
        result = checks.Result("proofs", False, PEM.splitlines())
        self.assertNotIn("FAKEKEYBODYLINE", json.dumps(result.to_dict()))
        self.assertNotIn("FAKEKEYBODYLINE", checks.render("full-check", [result]))

    def test_scrub_lines_keeps_the_line_count_for_text_without_secrets(self):
        self.assertEqual(secretguard.scrub_lines(["a", "b"]), ["a", "b"])


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.dest = tempfile.mkdtemp()

    def collect(self):
        return {f["path"]: f for f in proofs.collect(self.root, self.dest)}

    def test_recipient_audio_is_linked_only_when_explicitly_named_and_wav(self):
        audio = sample_wav()
        write(os.path.join(self.root, "f", "recipient.wav"), audio)
        write(os.path.join(self.root, "other", "recipient.wav"), b"test")
        write(os.path.join(self.root, "f", "private.wav"), audio)
        files = self.collect()
        self.assertEqual(files["f/recipient.wav"]["size"], len(audio))
        self.assertEqual(proofs.kind_of("f/recipient.wav"), "audio")
        self.assertIn("dropped", files["other/recipient.wav"])
        self.assertIn("dropped", files["f/private.wav"])

    def test_headers_and_truncated_captures_are_not_media(self):
        for name, header in (("call.mp4", bytes(4) + b"ftypisom"), ("call.webm", b"\x1aE\xdf\xa3"),
                             ("call.png", harness.PIXEL_PNG[:8]), ("call.jpg", b"\xff\xd8\xff"), ("call.gif", b"GIF89a")):
            self.assertFalse(proofs.visual_capture(name, header))
        self.assertTrue(proofs.png_payload(harness.PIXEL_PNG))
        self.assertFalse(proofs.png_payload(harness.PIXEL_PNG[:-1]))
        self.assertFalse(proofs.png_payload(harness.PIXEL_PNG[:43] + bytes(4) + harness.PIXEL_PNG[47:]))
        self.assertTrue(proofs.valid_wav(sample_wav()))
        self.assertFalse(proofs.valid_wav(b"RIFF" + bytes(4) + b"WAVE" + bytes(64)))
        self.assertFalse(proofs.valid_wav(sample_wav()[:-1]))

    def test_complete_visual_files_and_their_truncated_copies(self):
        for ext in ("png", "jpg", "gif", "mp4", "mov", "webm"):
            name = "blue." + ext
            data = harness.PIXEL_PNG if ext == "png" else blue_frame(ext)
            self.assertTrue(proofs.visual_capture(name, data), name)
            for cut in (12, len(data) // 2, len(data) - 1):
                self.assertFalse(proofs.visual_capture(name, data[:cut]), (name, cut))

    def test_gif_needs_a_complete_image_and_data_blocks(self):
        data = blue_frame("gif")
        image = data.rindex(b"\x2c\x00\x00\x00\x00\x10\x00\x10\x00")
        for broken in (empty_visual_files()["gif"], data[:image] + b";",
                       data[:image + 5] + bytes(2) + data[image + 7:],
                       data[:image + 11] + b"\x00;", data[:-4] + b"\x00;",
                       data[:-1] + b"\x21\xfe\xff\x00;", data[:-1] + data[image:-5] + b"\x00;"):
            self.assertFalse(proofs.visual_capture("preview.gif", broken))
        self.assertTrue(proofs.visual_capture("preview.gif", data[:-1] + data[image:]))

    def test_movie_needs_a_video_sample_in_media_data(self):
        for ext in ("mp4", "mov"):
            name = "recording." + ext
            data = blue_frame(ext)
            offset = data.index(b"stco") + 12
            size = data.index(b"stsz") + 8
            for broken in (empty_visual_files()[ext], data.replace(b"trak", b"free"),
                           data.replace(b"hdlr", b"free"), data.replace(b"vide", b"soun"),
                           data.replace(b"stsd", b"free"), data.replace(b"stsc", b"free"),
                           data[:offset] + bytes(4) + data[offset + 4:],
                           data[:size] + (len(data) + 1).to_bytes(4, "big") + data[size + 4:]):
                self.assertFalse(proofs.visual_capture(name, broken))

    def test_fragmented_movie_needs_a_complete_run_on_the_video_track(self):
        data = blue_frame("fragmented.mp4")
        self.assertTrue(proofs.visual_capture("stream.mp4", data))
        header, run = data.index(b"tfhd"), data.index(b"trun")
        for index, value in ((header + 8, 2), (header + 16, 0), (header + 16, 21),
                             (run + 8, 0), (run + 8, 0xffffffff), (run + 12, 0)):
            changed = data[:index] + value.to_bytes(4, "big") + data[index + 4:]
            self.assertFalse(proofs.visual_capture("stream.mp4", changed), (index, value))
        for kind in (b"moof", b"tfhd", b"trun", b"mdat"):
            self.assertFalse(proofs.visual_capture("stream.mp4", data.replace(kind, b"free")))

    def test_jpeg_needs_a_frame_and_nonempty_scans(self):
        data = blue_frame("jpg")
        frame = data.index(b"\xff\xc0")
        scan = data.index(b"\xff\xda")
        start = scan + 2 + int.from_bytes(data[scan + 2:scan + 4], "big")
        for broken in (b"\xff\xd8\xff\xda\xff\xd9", data[:frame] + data[scan:], data[:start] + data[-2:],
                       data[:frame + 5] + b"\0\0" + data[frame + 7:], data[:scan + 2] + b"\xff\xff" + data[scan + 4:],
                       data[:start] + b"\xff\xd0\xff\xd9", data[:start] + b"\xff\xe0\x00\x09\xff\xd9"):
            self.assertFalse(proofs.visual_capture("frame.jpeg", broken))
        self.assertTrue(proofs.visual_capture("frame.jpeg", data[:start] + b"\xff\x00\xff\xd0" + data[start:]))
        self.assertTrue(proofs.visual_capture("frame.jpeg", data[:-2] + b"\xff\x00\xff\xd9"))
        self.assertFalse(proofs.visual_capture("frame.jpeg", data[:frame] + b"\xff\xe1" +
                                               (len(data) - frame).to_bytes(2, "big") + data[frame:-2] + data[-2:]))

    def test_webm_lengths_must_fit_the_parent(self):
        self.assertEqual(proofs.webm_integer(memoryview(b"\x40\x89"), 0), (137, 2))
        self.assertEqual(proofs.webm_integer(memoryview(b"\x40\x89"), 0, identifier=True), (0x4089, 2))
        for data in (b"\x00", b"\x01\x00", b"\xa3", b"\xa3\xff", b"\xa3\x82a"):
            with self.assertRaises(ValueError):
                list(proofs.webm_elements(memoryview(data)))

    def test_streaming_webm_requires_a_whole_block_for_the_declared_video_track(self):
        data, block = streaming_webm()
        end = block + 2 + 43
        self.assertTrue(proofs.visual_capture("stream.webm", data))
        self.assertTrue(proofs.visual_capture("stream.webm", data[:end]))
        self.assertTrue(proofs.visual_capture("stream.webm", data[:end] + data[data.index(b"\x1f\x43\xb6\x75"):end]))
        for cut in range(end):
            self.assertFalse(proofs.visual_capture("stream.webm", data[:cut]), cut)
        for broken in (data[:block + 2] + b"\x82" + data[block + 3:], data[:block] + b"\xa3\x84" + data[block + 2:block + 6],
                       data[:block + 1] + b"\xff" + data[block + 2:], data[:end] + data[block:end - 1],
                       data.replace(b"V_VP9", b"A_OPU"), data[:block] + b"\x00",
                       data[:block + 5] + b"\x82" + data[block + 6:], data.replace(b"webm", b"xxxx")):
            self.assertFalse(proofs.visual_capture("stream.webm", broken))
        group = b"\xa0\xad\xa1" + data[block + 1:end]
        self.assertTrue(proofs.visual_capture("stream.webm", data[:block] + group))
        self.assertFalse(proofs.visual_capture("stream.webm", data[:block] + group[:-1]))

    def test_interfaces_need_an_action_and_an_outcome(self):
        for text in ("", "UI\nclick", "tests passed", "CLI\nok\n1", "API\npass\n2"):
            self.assertEqual(proofs.journey_format(text), "")
        for text in ("UI\nclick\nwelcome", "CLI\n$ kit marks\nskipped", "API\nGET /status\n200 OK"):
            self.assertEqual(proofs.journey_format(text), text.splitlines()[0])

    def test_legacy_records_need_a_readable_action_and_result(self):
        for kind, action in (("UI", "開く"), ("CLI", "$ 表示"), ("API", "GET /状態")):
            self.assertEqual(proofs.journey_format(f"{kind}\n{action}\n成功\n高さ 8 m"), kind)
            for broken in ("\u200b", "\u3000", "\x00", "\ufffd", "ok\x00", "\u200b\n\ufeff"):
                with self.subTest(kind=kind, broken=broken):
                    self.assertEqual(proofs.journey_format(f"{kind}\n{action}\n{broken}"), "")
                    self.assertEqual(proofs.journey_format(f"{kind}\n{broken}\n成功"), "")
        self.assertEqual(proofs.journey_format("CLI\n$ \u200b\nhello"), "")
        self.assertEqual(proofs.journey_format("API\nGET /status\x00\n200"), "")

    def test_readable_text_accepts_measurements_in_any_language(self):
        for sample in ("高さ 8.775 m", "零", "0", "↗", "⠓⠊", "한글", "e\u0301", "☀\ufe0f"):
            self.assertTrue(proofs.readable_text(sample))
        for sample in ("", "\x00x", "\ufffd", "\u3000", "\u200b", "\ufeff\n", "\u0301", "\ufe0f", "\U000e0100",
                       "\u2800", "\u115f", "\u1160", "\u3164", "\uffa0", "\u2800 \ufe0f\n\u200b"):
            self.assertFalse(proofs.readable_text(sample))

    def test_project_claims_need_a_checked_result_and_an_output_from_the_same_feature(self):
        record = b"claim=No mesh gaps\naction=Join the panels\nobserved=Zero open edges"
        path = os.path.join(self.root, "f")
        write(os.path.join(path, "journey.txt"), record)
        write(os.path.join(self.root, "other", "observations.txt"), b"edges 0")
        self.assertEqual(proofs.journey_snapshot("f", list(self.collect().values())), ("", ""))
        for data in (b"", b" \n", b"\x00binary", b"\xff", "\u3000".encode(), "\u200b".encode(), "\u2800\ufe0f".encode()):
            write(os.path.join(path, "observations.txt"), data)
            self.assertEqual(proofs.journey_snapshot("f", list(self.collect().values())), ("", ""))
        write(os.path.join(path, "observations.txt"), b"boundary edges 0\nfaces 156")
        for missing in (b"claim=No mesh gaps", b"action=Join the panels", b"observed=Zero open edges"):
            write(os.path.join(path, "journey.txt"), record.replace(missing, missing.split(b"=")[0] + b"= "))
            self.assertEqual(proofs.journey_snapshot("f", list(self.collect().values())), ("", ""))
        write(os.path.join(path, "journey.txt"), record.replace(b"Zero open edges", b"\xff"))
        self.assertEqual(proofs.journey_snapshot("f", list(self.collect().values())), ("", ""))
        write(os.path.join(path, "journey.txt"), record)
        self.assertTrue(proofs.journey_snapshot("f", list(self.collect().values()))[0])
        write(os.path.join(path, "journey.txt"), b"UI\nopen panel\nvisible")
        self.assertEqual(proofs.journey_snapshot("f", list(self.collect().values())), ("", ""))

    def test_direct_recording_can_support_a_nonvisual_claim(self):
        write(os.path.join(self.root, "f", "journey.txt"), b"claim=Tone audible\naction=Play tone\nobserved=440 Hz")
        write(os.path.join(self.root, "f", "recipient.wav"), sample_wav())
        self.assertTrue(proofs.journey_snapshot("f", list(self.collect().values()))[0])

    def test_a_ui_journey_needs_its_own_kept_media_even_after_a_successful_preview(self):
        write(os.path.join(self.root, "f", "journey.txt"), b"UI\nclick\nwelcome")
        write(os.path.join(self.root, "other", "screen.png"), b"other")
        path = os.path.join(self.root, "f", "screen.png")
        os.symlink(os.path.join(self.root, "other", "screen.png"), path)
        self.assertEqual(proofs.journey_snapshot("f", list(self.collect().values())), ("", ""))
        os.unlink(path)
        for body, expected in [(harness.PIXEL_PNG, "UI"), (b"", ""), (b"tests passed", ""), (b"x" * (proofs.MAX_FILE + 1), "")]:
            write(path, body)
            self.assertEqual(proofs.journey_snapshot("f", list(self.collect().values()))[0], expected)

    def test_runner_verdict_checks_the_files_when_each_command_exits(self):
        config = settings.load_text('feature "noop" proof="true"\nfeature "app" proof="sh app.sh"\nproperty "prop" run="true"\n')
        def run(_line, label):
            if label == "proof app":
                for folder in ("app", "noop"):
                    write(os.path.join(self.root, folder, "journey.txt"), b"CLI\n$ app\nwelcome")
            return 0, ""
        result = checks.run_builtin("proofs", checks.Context(self.root, config, None, role="runner",
                                                            proof_runner=run, evidence_root=self.root))
        self.assertIn('feature "noop": command passed [advisory]', result.lines)
        self.assertIn('feature "app": works [advisory]', result.lines)
        self.assertIn('property "prop": works [advisory]', result.lines)
        del result.data[1]["journey"]
        self.assertIn('feature "app": command passed [advisory]', proofs.verdict_lines(result.data))

    def test_only_safe_types_are_copied_and_the_rest_never_reach_the_ref(self):
        write(os.path.join(self.root, "f", "screen.png"), b"\x89PNG")
        write(os.path.join(self.root, "f", "run.log"), ("token ghp_" + "a" * 30 + "\n").encode())
        write(os.path.join(self.root, "f", ".env"), b"SECRET=hunter2hunter2")
        write(os.path.join(self.root, "f", "id_rsa"), b"extensionless")
        write(os.path.join(self.root, "f", "key.pem"), b"pem")
        write(os.path.join(self.root, "f", ".git", "config.log"), b"inside a dot folder")
        files = self.collect()
        self.assertEqual(sorted(files), ["f/id_rsa", "f/key.pem", "f/run.log", "f/screen.png"])
        self.assertIn("dropped", files["f/id_rsa"])
        self.assertIn("dropped", files["f/key.pem"])
        self.assertNotIn("size", files["f/key.pem"])
        copied = sorted(os.path.relpath(os.path.join(t, n), self.dest) for t, _, ns in os.walk(self.dest) for n in ns)
        self.assertEqual(copied, ["f/run.log", "f/screen.png"])
        with open(os.path.join(self.dest, "f", "run.log")) as handle:
            self.assertNotIn("ghp_", handle.read())

    def test_unportable_capture_is_dropped_before_publish_and_does_not_earn_credit(self):
        write(os.path.join(self.root, "app", "journey.txt"), b"CLI\n$ app\nwelcome")
        path = "app/" + ("d" * 190 + "/") * 4 + "screen.png"
        write(os.path.join(self.root, path), harness.PIXEL_PNG)
        files = self.collect()
        self.assertIn("review packet", files[path]["dropped"])
        self.assertEqual(proofs.journey_snapshot("app", list(files.values())), ("", ""))
        self.assertFalse(os.path.isfile(os.path.join(self.dest, path)))

    def test_links_and_oversize_files_are_not_copied(self):
        outside = os.path.join(tempfile.mkdtemp(), "outside.log")
        write(outside, b"private")
        os.makedirs(self.root, exist_ok=True)
        os.symlink(outside, os.path.join(self.root, "link.log"))
        os.symlink(os.path.dirname(outside), os.path.join(self.root, "linkdir"))
        write(os.path.join(self.root, "big.log"), b"x" * (proofs.MAX_FILE + 1))
        files = self.collect()
        self.assertEqual(list(files), ["big.log"])
        self.assertIn("dropped", files["big.log"])
        self.assertFalse(os.path.exists(os.path.join(self.dest, "link.log")))
        self.assertFalse(os.path.exists(os.path.join(self.dest, "linkdir")))

    def test_a_link_swapped_in_after_the_look_is_not_followed(self):
        target = os.path.join(tempfile.mkdtemp(), "secret.log")
        write(target, b"private")
        link = os.path.join(self.root, "a.log")
        os.makedirs(self.root, exist_ok=True)
        os.symlink(target, link)
        self.assertIsNone(proofs.read_regular(link, 1000))
        self.assertIsNone(proofs.read_regular(self.root, 1000))


class HistoryCapTest(unittest.TestCase):
    def test_every_feature_keeps_its_newest_runs_so_many_features_can_still_graduate(self):
        history = [{"feature": "f%d" % (i % 60), "ok": True, "n": i} for i in range(60 * 30)]
        kept = proofs.cap_history(history, per_feature=20)
        counts = {}
        for row in kept:
            counts[row["feature"]] = counts.get(row["feature"], 0) + 1
        self.assertEqual(set(counts.values()), {20})
        self.assertEqual(len(counts), 60)
        self.assertEqual([r["n"] for r in kept], sorted(r["n"] for r in kept))
        self.assertGreater(len(kept), 0)
        self.assertEqual(kept[-1]["n"], 60 * 30 - 1)

    def test_the_merged_history_keeps_over_forty_features_at_the_graduation_count(self):
        ws = runner.Workspace.__new__(runner.Workspace)
        ws.root = tempfile.mkdtemp()
        ws.git_dir = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", "--bare", ws.git_dir], check=True)
        need = 50
        for _ in range(need):
            ws.record_proofs({"pr": 1, "proofs": [{"feature": "f%d" % i, "ok": True} for i in range(45)]})
        history = ws.load_state()["proof_history"]
        for i in range(45):
            self.assertEqual(proofs.stats(history, "f%d" % i)["green"], need)

    def test_the_default_runs_to_graduate_is_15(self):
        self.assertEqual(proofs.limits(settings.load_text(""))["min_runs"], 15)


class PublishEvidenceTest(unittest.TestCase):
    def workspace(self, push):
        git_dir = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", "--bare", git_dir], check=True)
        ws = runner.Workspace.__new__(runner.Workspace)
        ws.git_dir = git_dir
        ws.push = push
        ws.git_lock = contextlib.nullcontext
        return ws

    def test_a_failed_push_returns_a_note_instead_of_raising(self):
        def push(_refspec):
            raise errors.KitError("git push failed: network is down")
        ws = self.workspace(push)
        drop = tempfile.mkdtemp()
        write(os.path.join(drop, "f", "out.log"), b"ok")
        got = runner.publish_evidence(ws, 7, drop, [{"feature": "f", "ok": True}])
        self.assertIn("evidence not published", got["error"])
        self.assertNotIn("commit", got)

    def feature(self, drop, name):
        interface, digest = proofs.journey_snapshot(name, proofs.collect(drop, None, [name]))
        return dict(feature=name, kind="feature", ok=True, evidence_dir=name, command=name, required=True,
                    journey=interface, capture=digest)

    def test_publication_and_verification_require_media_content(self):
        ws = self.workspace(lambda ref: None)
        with tempfile.TemporaryDirectory() as drop:
            rows = []
            recording, block = streaming_webm()
            for stem, name, data, incomplete in (
                    ("image", "screen.png", harness.PIXEL_PNG, harness.PIXEL_PNG[:12]),
                    ("jpeg", "screen.jpg", blue_frame("jpg"), b"\xff\xd8\xff\xda\xff\xd9"),
                    ("video", "screen.webm", recording, recording[:block + 8]),
                    *((ext, "screen." + ext, blue_frame(ext), empty) for ext, empty in empty_visual_files().items()),
                    ("audio", "recipient.wav", sample_wav(), sample_wav()[:12])):
                journey = (b"UI\nShow pixel\nVisible" if stem != "audio" else
                           b"claim=Signal\naction=Record\nobserved=16 samples")
                for status, media in (("incomplete", incomplete), ("cut", data[:-1]), ("full", data)):
                    folder = stem + "-" + status
                    write(os.path.join(drop, folder, "journey.txt"), journey)
                    write(os.path.join(drop, folder, name), media)
                    rows.append(self.feature(drop, folder))
            names = [row["feature"] for row in rows]
            got = proofs.publish_evidence(ws.git_dir, 7, drop, rows, "agent", ws.push, head="abc")
            published = proofs.published_captures(ws.git_dir, got["commit"], names)
            self.assertEqual(sorted(proofs.verified_journeys(7, "abc", published, names)),
                             sorted(name for name in names if name.endswith("-full")))
            for row in rows:
                evidence = marks.Evidence()
                evidence.proofs, evidence.evidence_posted = [row], True
                self.assertEqual(marks.proof_mark(evidence)[0], "applied" if row["feature"].endswith("-full") else "skipped")

    def test_unreadable_legacy_results_stay_skipped_after_publication(self):
        ws = self.workspace(lambda ref: None)
        with tempfile.TemporaryDirectory() as drop:
            rows = []
            outcomes = {"bad": b"\xff", "nul": b"\x00", "blank": "\u200b".encode(), "empty-cell": "\u2800".encode(),
                        "selector": "\ufe0f".encode(), "filler": "\u3164".encode(), "mark": "\u0301".encode(),
                        "ok": "成功".encode(), "braille": "⠓⠊".encode()}
            for kind, action in (("UI", "Tap"), ("CLI", "$ app"), ("API", "GET /")):
                for case, outcome in outcomes.items():
                    folder = kind.lower() + "-" + case
                    write(os.path.join(drop, folder, "journey.txt"), f"{kind}\n{action}\n".encode() + outcome)
                    if kind == "UI":
                        write(os.path.join(drop, folder, "screen.png"), harness.PIXEL_PNG)
                    rows.append(self.feature(drop, folder))
            got = proofs.publish_evidence(ws.git_dir, 7, drop, rows, "agent", ws.push, head="abc")
            names = [row["feature"] for row in rows]
            files = proofs.published_captures(ws.git_dir, got["commit"], names)
            verified = proofs.verified_journeys(7, "abc", files, names)
            self.assertEqual(sorted(verified), ["api-braille", "api-ok", "cli-braille", "cli-ok", "ui-braille", "ui-ok"])
            for row in rows:
                evidence = marks.Evidence()
                evidence.proofs, evidence.evidence_posted = [row], True
                self.assertEqual(marks.proof_mark(evidence)[0], "applied" if row["feature"] in verified else "skipped")

    def test_repeated_or_unexpected_results_never_multiply_snapshot_work(self):
        data = b"CLI\n$ hello\nhi"
        files = {name + "/journey.txt": data for name in ("one", "two", "other")}

        def result(name):
            path = name + "/journey.txt"
            record, digest = proofs.journey_snapshot(name, [proofs.file_info(path, data)])
            return dict(kind="feature", feature=name, evidence_dir=name, ok=True, command=name, journey=record, capture=digest)

        results = [result("one")] * 10000 + [result("other"), result("two")]
        files["summary.json"] = json.dumps(dict(pr=7, head="abc", results=results)).encode()
        with mock.patch.object(proofs, "journey_snapshot", wraps=proofs.journey_snapshot) as snapshots:
            self.assertEqual(proofs.verified_journeys(7, "abc", files, ["one", "two"]), {"two": ("two", "CLI")})
            self.assertEqual(snapshots.call_count, 1)

    def test_only_a_commit_id_from_the_summary_can_reach_git(self):
        for head in (["a"], "main", "-h"):
            author = runner.AuthorRun("", {"head": head, "results": []}, {}, {"app": "app"}, {"app": "app"})
            with mock.patch.object(gitutil, "run") as git:
                judged = runner.judge_new_feature_rows(mock.Mock(), {"number": 7}, "a" * 40, author)
                self.assertFalse(judged["app"][0])
                git.assert_not_called()

    def test_existing_and_new_features_share_one_listing_limit_in_judgment_and_review(self):
        ws = self.workspace(lambda ref: None)
        ws.gh = github.FakeGitHub("", "reviewer")
        policy = 'feature "old" proof="old"\n'
        ws.show = lambda rev, path: policy if rev == "base" else policy + 'feature "new" proof="new"\n'
        pr = {"number": 7, "head_repo_path": ws.git_dir}
        with tempfile.TemporaryDirectory() as drop:
            for folder in ("old", "new"):
                write(os.path.join(drop, folder, "journey.txt"), b"CLI\n$ app\nhello")
            results = [self.feature(drop, name) for name in ("old", "new")]
            got = proofs.publish_evidence(ws.git_dir, 7, drop, results, "agent", ws.push, head="abc")
        comment = proofs.author_summary_line("abc", False, got["commit"], results)
        args = (ws, pr, "base", "abc", settings.load_text(policy))
        with mock.patch.object(runner, "author_evidence_text", return_value=comment):
            self.assertIn("new/journey.txt", runner.author_run(*args).files)
            with mock.patch.object(ws.gh, "evidence_files", side_effect=errors.KitError("unavailable")):
                self.assertEqual(runner.author_run(*args).files, {})
            with mock.patch.object(proofs, "MAX_EVIDENCE_ENTRIES", 3):
                self.assertIn("new/journey.txt", proofs.published_captures(ws.git_dir, got["commit"], ["new"]))
                for review_mode in (False, True):
                    run = runner.author_run(*args, for_review=review_mode)
                    self.assertEqual(run.files, {})
                    with mock.patch.object(proofs, "is_fresh", return_value=True):
                        self.assertFalse(runner.judge_new_feature_rows(ws, pr, "abc", run)["new"][0])

    def test_changed_proof_uses_the_command_from_each_source_in_the_packet(self):
        ws = self.workspace(lambda ref: None)
        ws.gh = github.FakeGitHub("", "reviewer")
        base = 'feature "app" proof="sh old.sh"\nfeature "removed" proof="true"\n'
        ws.show = lambda rev, path: base if rev == "base" else 'feature "app" proof="sh new.sh"\n'
        config = settings.load_text(base)
        with tempfile.TemporaryDirectory() as drop, tempfile.TemporaryDirectory() as packet:
            path = os.path.join(drop, "app", "journey.txt")
            write(path, b"CLI\n$ sh old.sh\nold result")
            previous = [dict(self.feature(drop, "app"), command="sh old.sh")]
            head = runner.publish_evidence(ws, 7, drop, previous)["commit"]
            record = dict(proofs=previous, evidence=runner.publish_evidence(ws, 7, drop, previous, head))
            write(path, b"CLI\n$ sh new.sh\nnew result")
            revised = [dict(self.feature(drop, "app"), command="sh new.sh")]
            commit = proofs.publish_evidence(ws.git_dir, 7, drop, revised, "agent", ws.push, head=head)["commit"]
            pr = dict(number=7, head_sha=head, head_repo_path=ws.git_dir)
            comment = proofs.author_summary_line(head, False, commit, revised)
            with mock.patch.object(runner, "author_evidence_text", return_value=comment):
                author = runner.author_run(ws, pr, "base", head, config, for_review=True)
            self.assertEqual(author.commands, {"app": "sh new.sh"})
            self.assertEqual(author.new_rows, {})
            evidence, runner_files, text, author_files = runner.review_inputs(ws, pr, record, config, author)
            review.write_packet(packet, "diff", "rules", evidence, "body", author_evidence=text,
                                author_files=author_files, runner_files=runner_files)
            for source, report, version in (("author", text, "new"), ("runner", evidence, "old")):
                self.assertIn("sh %s.sh" % version, report)
                with open(os.path.join(packet, source, "app", "journey.txt")) as handle:
                    self.assertEqual(handle.read(), "CLI\n$ sh %s.sh\n%s result" % (version, version))
            swapped = author._replace(commands={"app": "sh old.sh"})
            revised_config = settings.load_text(ws.show(head, "kit-settings"))
            _, runner_files, _, author_files = runner.review_inputs(ws, pr, record, revised_config, swapped)
            self.assertEqual((runner_files, author_files), ({}, {}))

    def test_private_fork_snapshot_reaches_only_review_and_never_earns_a_mark(self):
        ws = self.workspace(lambda ref: None)
        ws.repo = "org/app"
        ws.gh = github.RealGitHub(None, "runner")
        policy = "role agent github=agent\n"
        config = settings.load_text(policy)
        ws.show = lambda rev, path: policy if rev == "base" else policy + 'feature "app" proof="app"\n'
        with open(os.path.join(harness.ROOT, "tests/fixtures/demo-repo.png"), "rb") as fixture:
            screenshot = fixture.read()
        with tempfile.TemporaryDirectory() as drop:
            write(os.path.join(drop, "app", "journey.txt"), b"UI\nopen the demo repo view\nPR 7 shows passed, certified")
            write(os.path.join(drop, "app", "panel.png"), screenshot)
            results = [self.feature(drop, "app")]
            head = runner.publish_evidence(ws, 7, drop, results)["commit"]
            commit = proofs.publish_evidence(ws.git_dir, 7, drop, results, "agent", ws.push, head=head)["commit"]
            files = proofs.published_captures(ws.git_dir, commit, ["app"])
        pr = dict(number=7, author="agent", private=True, head_sha=head, head_repo="agent/fork", repo=ws.repo)
        publication = proofs.AUTHOR_EVIDENCE_MARKER + "\n" + proofs.author_summary_line(head, False, commit, results)
        comment = dict(body=publication, author="agent")
        blobs = {("%040x" % i): path for i, path in enumerate(files, 1)}
        requests = []

        def read(method, path, **opts):
            requests.append(path)
            if path in ("/repos/agent/fork", "/repos/agent/fork/git/ref/kit/evidence/pr-7"):
                raise appaccess.NotFound("hidden")
            if path == "/repos/org/app/git/trees/" + commit + "?recursive=1":
                return dict(truncated=False, tree=[dict(type="blob", mode="100644", sha=sha, path=name, size=len(files[name]))
                                                   for sha, name in blobs.items()])
            self.assertTrue(path.startswith("/repos/org/app/git/blobs/"))
            return files[blobs[path.split("/")[-1]]]

        with mock.patch.object(ws.gh, "list_comments", return_value=[comment]), mock.patch.object(ws.gh, "_call", read):
            author = runner.author_run(ws, pr, "base", head, config, for_review=True)
            self.assertFalse(runner.judge_new_feature_rows(ws, pr, head, author)["app"][0])
            self.assertEqual(len(requests), 2)
            evidence, runner_files, text, captures = runner.review_inputs(ws, pr, {}, config, author)
            self.assertIn("review only", text)
            self.assertIsNone(runner_files)
            with tempfile.TemporaryDirectory() as packet:
                review.write_packet(packet, "diff", "rules", evidence, "body", author_evidence=text, author_files=captures)
                with open(os.path.join(packet, "author/app/panel.png"), "rb") as image:
                    self.recovered_image = image.read()
                self.assertEqual(self.recovered_image, screenshot)
                with open(os.path.join(packet, "author-evidence.md"), encoding="utf-8") as index:
                    self.observations = "Private fork simulation, reviewer received author/app/panel.png (demo repo screenshot)\n" + index.read()
                self.assertFalse(os.path.exists(os.path.join(packet, "runner")))
            self.assertEqual(sum("/trees/" in path for path in requests), 1)
            found = marks.Evidence()
            found.author_judged = runner.judge_new_feature_rows(ws, pr, head, author)
            self.assertFalse(found.author_judged["app"][0])
            state, reason = marks.proof_mark(found)
            self.assertEqual(state, "skipped")
            self.assertIn("private fork", reason)
            self.assertIn("Owner", reason)
            self.assertNotIn("test-drive and kit pr again", reason)
            self.observations += "Feature proof with evidence: %s: %s" % (state, reason)
            files["app/journey.txt"] = b"UI\nopen other panel\nvisible"
            text, captures = runner.author_review_inputs(ws, pr, config, author)
            self.assertIn("no verified capture", text)
            self.assertFalse(captures)
            requests.clear()
            for other in (dict(pr, head_sha="b" * 40), dict(pr, author="other")):
                self.assertFalse(runner.author_review_inputs(ws, other, config, author)[1])
            self.assertEqual(requests, [])

    def test_visible_fork_with_missing_or_moved_ref_does_not_use_base_snapshot(self):
        gh = github.RealGitHub(None, "runner")
        pr = dict(number=7, private=True, head_repo="agent/fork", repo="org/app")
        with mock.patch.object(gh, "_call", side_effect=[appaccess.NotFound("missing"), {}]) as api:
            with self.assertRaises(appaccess.NotFound):
                gh.evidence_files(pr, "c" * 40, ["app"])
            self.assertEqual(api.call_count, 2)
        moved = dict(ref=proofs.evidence_ref(7), object=dict(type="commit", sha="b" * 40))
        with mock.patch.object(gh, "_call", return_value=moved) as api:
            self.assertEqual(gh.evidence_files(pr, "c" * 40, ["app"]), {})
            self.assertEqual(api.call_count, 1)

    def test_fork_reads_only_the_tip_tree_and_size_checked_blobs(self):
        gh = github.RealGitHub(lambda: ("", 1e12), "reviewer")
        pr = {"number": 7, "head_repo": "org/fork"}
        commit = "c" * 40
        tip = dict(ref=proofs.evidence_ref(7), object=dict(type="commit", sha=commit))
        data = b"CLI\n$ hello\nhi"
        item = dict(type="blob", mode="100644", sha="a" * 40, path="app/journey.txt", size=len(data))
        listing = dict(truncated=False, tree=[item])
        calls = []

        def response(request, timeout):
            path = request.full_url.split("/git/")[1]
            calls.append(path)
            if path == "ref/kit/evidence/pr-7":
                return io.BytesIO(json.dumps(tip).encode())
            if path == "trees/" + commit + "?recursive=1":
                return io.BytesIO(json.dumps(listing).encode())
            self.assertEqual(path, "blobs/" + item["sha"])
            self.assertEqual(request.get_header("Accept"), "application/vnd.github.raw")
            return io.BytesIO(data)

        with mock.patch.object(github.urllib.request, "urlopen", response):
            self.assertEqual(gh.evidence_files(pr, commit, ["app"]), {"app/journey.txt": data})
            self.assertEqual(len(calls), 3)
            for size in (len(data) - 1, len(data) + 1, proofs.MAX_FILE + 1):
                calls.clear()
                item["size"] = size
                self.assertEqual(gh.evidence_files(pr, commit, ["app"]), {})
                self.assertEqual(len(calls), 2 if size > proofs.MAX_FILE else 3)
            listing["truncated"] = True
            item["size"] = len(data)
            self.assertEqual(gh.evidence_files(pr, commit, ["app"]), {})
            tip["object"]["sha"] = "b" * 40
            calls.clear()
            self.assertEqual(gh.evidence_files(pr, commit, ["app"]), {})
            self.assertEqual(len(calls), 1)

    def test_author_can_publish_over_unrelated_history_without_importing_it(self):
        ws = self.workspace(lambda ref: None)
        ws.gh = github.FakeGitHub("", "reviewer")
        ws.show = lambda rev, path: 'feature "app" proof="app"\n'
        with tempfile.TemporaryDirectory() as fork, tempfile.TemporaryDirectory() as drop:
            gitutil.run(["init", "-q", "--bare"], cwd=fork)
            write(os.path.join(drop, "app", "journey.txt"), b"CLI\n$ app\nhello")
            results = [self.feature(drop, "app")]
            tip = proofs.publish_evidence(fork, 7, drop, results, "agent", ws.push, head="abc")["commit"]
            blob = gitutil.run(["hash-object", "-w", "--stdin"], cwd=fork, input_text="x" * (proofs.MAX_FILE + 1)).stdout.strip()
            tree = gitutil.run(["mktree"], cwd=fork, input_text="100644 blob %s\tunrelated\n" % blob).stdout.strip()
            env = {"GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@localhost",
                   "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@localhost"}
            parents = []
            for _ in range(32):
                parents = ["-p", gitutil.out(["commit-tree", tree, "-m", "prior"] + parents, cwd=fork, env=env)]
            head = gitutil.out(["commit-tree", tip + "^{tree}", "-m", "proof"] + parents, cwd=fork, env=env)
            gitutil.run(["update-ref", proofs.evidence_ref(7), head], cwd=fork)
            pr = {"number": 7, "head_repo_path": fork}
            comment = proofs.author_summary_line("abc", False, head, results)
            with mock.patch.object(runner, "author_evidence_text", return_value=comment):
                run = runner.author_run(ws, pr, "base", "abc", settings.load_text(ws.show("base", "kit-settings")), for_review=True)
            self.assertIn("app/journey.txt", run.files)
            for oid in (head, parents[1], blob):
                self.assertIsNone(gitutil.rev(oid, cwd=ws.git_dir))

    def test_oversized_response_stops_at_the_limit_before_parsing(self):
        gh = github.RealGitHub(lambda: ("", 1e12), "reviewer")
        stream = mock.MagicMock()
        stream.__enter__.return_value = stream
        stream.read.return_value = b"x" * 8193
        with mock.patch.object(github.urllib.request, "urlopen", return_value=stream):
            with self.assertRaisesRegex(errors.KitError, "evidence limit"):
                gh.evidence_files({"number": 7, "head_repo": "org/fork"}, "c" * 40, ["app"])
        stream.read.assert_called_once_with(8193)

    def test_custom_observations_follow_the_command_into_review_and_cannot_be_swapped(self):
        ws = self.workspace(lambda ref: None)
        with tempfile.TemporaryDirectory() as drop, tempfile.TemporaryDirectory() as packet:
            path = os.path.join(drop, "probe", "observations.txt")
            write(os.path.join(drop, "probe", "journey.txt"), b"claim=Light turns on\naction=Press pad\nobserved=18 lux")
            samples = "照度 (lux)\nt=0 lux=0\nt=1 lux=18\n".encode()
            write(path, samples)
            results = [self.feature(drop, "probe")]
            got = proofs.publish_evidence(ws.git_dir, 7, drop, results, "agent", ws.push, head="abc")
            files = proofs.published_captures(ws.git_dir, got["commit"], ["probe"])
            verified = proofs.verified_journeys(7, "abc", files, ["probe"])
            summary = proofs.read_author_summary(proofs.author_summary_line("abc", False, got["commit"], results))
            self.assertTrue(proofs.judge_author_proofs({"probe": "probe"}, summary, lambda head: [], verified)["probe"][0])
            review.write_packet(packet, "diff", "rules", "results", "body", author_files=files, runner_files=files)
            for source in ("author", "runner"):
                with open(os.path.join(packet, source, "probe", "observations.txt"), "rb") as handle:
                    self.assertEqual(handle.read(), samples)
            files["probe/observations.txt"] = b"t=1 lux=1"
            self.assertEqual(proofs.verified_journeys(7, "abc", files, ["probe"]), {})
            del files["probe/observations.txt"]
            self.assertEqual(proofs.verified_journeys(7, "abc", files, ["probe"]), {})
            write(path, b"t=1 lux=1")
            write(os.path.join(drop, "control", "journey.txt"), b"CLI\n$ read lamp\non")
            results.append(self.feature(drop, "control"))
            head = got["commit"]
            got = runner.publish_evidence(ws, 7, drop, results, head)
            self.assertEqual(results[0]["journey"], "")
            names = ["probe", "control"]
            files = proofs.published_captures(ws.git_dir, got["commit"], names)
            self.assertEqual(files["probe/observations.txt"], b"t=1 lux=1")
            summary = proofs.read_author_summary(proofs.author_summary_line(head, False, got["commit"], results))
            author = runner.AuthorRun("quoted replacement t=1 lux=1", summary, files, {key: key for key in names}, {})
            config = settings.load_text('feature "probe" proof="probe"\nfeature "control" proof="control"\n')
            pr = {"number": 7, "head_sha": head}
            record = {"proofs": results, "evidence": got}
            evidence, runner_files, author_text, author_files = runner.review_inputs(ws, pr, record, config, author)
            with tempfile.TemporaryDirectory() as checked:
                review.write_packet(checked, "diff", "rules", evidence, "body", author_evidence=author_text,
                                    author_files=author_files, runner_files=runner_files)
                for source, report in (("runner", "evidence.md"), ("author", "author-evidence.md")):
                    self.assertEqual(os.listdir(os.path.join(checked, source)), ["control"])
                    with open(os.path.join(checked, report)) as handle:
                        text = handle.read()
                    self.assertIn("probe has no verified capture", text)
                    self.assertNotIn("lux=1", text)
            comment = proofs.render_evidence(results, got["files"], str, lambda path: files[path].decode(), "", "host")
            self.assertNotIn("lux=1", comment)
            self.assertIn("read lamp", comment)
            summary["dirty"] = True
            self.assertFalse(runner.review_inputs(ws, pr, record, config, author)[3])
            summary["dirty"] = False
            summary["results"][1]["capture"] = "replaced"
            self.assertFalse(runner.review_inputs(ws, pr, record, config, author)[3])
            results[1]["capture"] = "replaced"
            self.assertFalse(runner.review_inputs(ws, pr, record, config, author)[1])

    def test_git_excludes_and_filters_cannot_leave_a_false_runner_mark(self):
        for rule, contents in (("exclude", b"*.png\n"), ("attributes", b"*.png text\n")):
            with self.subTest(rule=rule), tempfile.TemporaryDirectory() as drop:
                ws = self.workspace(lambda ref: None)
                write(os.path.join(ws.git_dir, "info", rule), contents)
                write(os.path.join(drop, "app", "journey.txt"), b"UI\nplay\nwelcome")
                write(os.path.join(drop, "app", "screen.png"), harness.PIXEL_PNG)
                results = [self.feature(drop, "app")]
                self.assertEqual(results[0]["journey"], "UI")
                got = runner.publish_evidence(ws, 7, drop, results)
                published = proofs.published_captures(ws.git_dir, got["commit"], [item["feature"] for item in results])
                if rule == "attributes":
                    self.assertEqual(sorted(published), ["summary.json"])
                else:
                    self.assertEqual(sorted(published), ["app/journey.txt", "summary.json"])
                self.assertEqual(json.loads(published["summary.json"])["results"][0]["journey"], "")
                self.assertIn("Git omitted or changed", str(got["files"]))
                evidence = marks.Evidence()
                evidence.proofs = results
                evidence.evidence_posted = True
                self.assertEqual(marks.proof_mark(evidence)[0], "skipped")

    def test_bad_extra_media_cannot_be_ignored_at_the_end_of_the_command(self):
        with tempfile.TemporaryDirectory() as drop:
            write(os.path.join(drop, "app", "journey.txt"), b"UI\nplay\nwelcome")
            write(os.path.join(drop, "app", "screen.png"), harness.PIXEL_PNG)
            self.assertEqual(self.feature(drop, "app")["journey"], "UI")
            write(os.path.join(drop, "app", "extra.png"), b"invalid")
            self.assertEqual(self.feature(drop, "app")["journey"], "")

    def test_linked_capture_disqualifies_only_its_own_feature_at_completion_and_publication(self):
        ws = self.workspace(lambda ref: None)
        names = ["app", "other"]
        config = settings.load_text('feature "app" proof="app"\nfeature "other" proof="other"\n')
        for target in ("missing", "screen.png", ".folder"):
            for stage in ("command", "publication"):
                with self.subTest(target=target, stage=stage), tempfile.TemporaryDirectory() as drop:
                    link = os.path.join(drop, "app", "extra.png")
                    def run(line, label):
                        folder = os.path.join(drop, label.split()[1])
                        write(os.path.join(folder, "journey.txt"), b"UI\nOpen\nVisible")
                        write(os.path.join(folder, "screen.png"), harness.PIXEL_PNG)
                        if label == "proof app":
                            os.mkdir(os.path.join(folder, ".folder"))
                            if stage == "command":
                                os.symlink(target, link)
                        return 0, ""
                    rows = proofs.run_all(config, run, drop, [])
                    self.assertEqual([r["journey"] for r in rows], ["" if stage == "command" else "UI", "UI"])
                    if stage == "publication":
                        os.symlink(target, link)
                    got = proofs.publish_evidence(ws.git_dir, 7, drop, rows, "agent", ws.push, head="abc")
                    self.assertTrue(any(f["path"] == "app/extra.png" and f.get("dropped") for f in got["files"]))
                    files = proofs.published_captures(ws.git_dir, got["commit"], names)
                    self.assertNotIn("app/extra.png", files)
                    self.assertEqual([r["journey"] for r in rows], ["", "UI"])
                    self.assertEqual(proofs.verified_journeys(7, "abc", files, names), {"other": ("other", "UI")})

    @mock.patch.object(proofs, "MAX_FILE", 64)
    def test_a_summary_the_reader_cannot_accept_is_never_pushed(self):
        pushed = []
        ws = self.workspace(pushed.append)
        with tempfile.TemporaryDirectory() as drop:
            write(os.path.join(drop, "app", "journey.txt"), b"CLI\n$ app\nhello")
            got = proofs.publish_evidence(ws.git_dir, 7, drop, [self.feature(drop, "app")], "agent", ws.push)
            self.assertIn("generated summary exceeds", got["error"])
            self.assertFalse(pushed)

    def test_generated_summary_survives_json_excludes_and_filters(self):
        ws = self.workspace(lambda ref: None)
        write(os.path.join(ws.git_dir, "info", "exclude"), b"*.json\n")
        write(os.path.join(ws.git_dir, "info", "attributes"), b"*.json working-tree-encoding=UTF-16\n")
        with tempfile.TemporaryDirectory() as drop:
            write(os.path.join(drop, "app", "journey.txt"), b"CLI\n$ app\nhello")
            write(os.path.join(drop, "app", "ignored.json"), b"{}")
            results = [self.feature(drop, "app")]
            got = proofs.publish_evidence(ws.git_dir, 7, drop, results, "agent", ws.push, head="abc")
            self.assertNotIn("error", got)
            files = proofs.published_captures(ws.git_dir, got["commit"], ["app"])
            self.assertEqual(json.loads(files["summary.json"]), {"pr": 7, "head": "abc", "results": results})
            self.assertEqual(proofs.verified_journeys(7, "abc", files, ["app"]), {"app": ("app", "CLI")})
            names = gitutil.out(["ls-tree", "-r", "--name-only", got["commit"]], cwd=ws.git_dir)
            self.assertNotIn("ignored.json", names)

    @mock.patch.object(proofs, "MAX_FILE", 2048)
    def test_an_extra_unusable_capture_invalidates_only_its_feature(self):
        ws = self.workspace(lambda ref: None)

        def git(args, text=""):
            return gitutil.run(args, cwd=ws.git_dir, input_text=text).stdout.strip()

        with tempfile.TemporaryDirectory() as drop:
            write(os.path.join(drop, "app", "journey.txt"), b"UI\nplay\nwelcome")
            write(os.path.join(drop, "app", "screen.png"), harness.PIXEL_PNG)
            write(os.path.join(drop, "other", "journey.txt"), b"CLI\n$ app\nhello")
            results = [self.feature(drop, name) for name in ("app", "other")]
            got = proofs.publish_evidence(ws.git_dir, 7, drop, results, "agent", ws.push, head="abc")
            write(os.path.join(drop, "big.png"), b"\x89PNG\r\n\x1a\n" + b"x" * (proofs.MAX_FILE - 7))
            big = git(["hash-object", "-w", os.path.join(drop, "big.png")])
        commit = got["commit"]
        names = ["app", "other"]
        original = proofs.published_captures(ws.git_dir, commit, names)
        self.assertEqual(sorted(proofs.verified_journeys(7, "abc", original, names)), names)
        entries = git(["ls-tree", commit + ":app"])
        empty = git(["hash-object", "-w", "--stdin"])
        invalid = git(["hash-object", "-w", "--stdin"], "unreadable")
        for mode, blob in (("100644", big), ("100644", empty), ("100644", invalid), ("120000", invalid)):
            with self.subTest(mode=mode, blob=blob):
                app = git(["mktree"], entries + "\n%s blob %s\textra.png\n" % (mode, blob))
                tree = git(["mktree"], git(["ls-tree", commit]).replace(git(["rev-parse", commit + ":app"]), app))
                files = proofs.published_captures(ws.git_dir, tree, names)
                verified = proofs.verified_journeys(7, "abc", files, names)
                self.assertEqual(verified, {"other": ("other", "CLI")})
                self.assertEqual(sorted(files), ["other/journey.txt", "summary.json"])
                summary = proofs.read_author_summary(proofs.author_summary_line("abc", False, tree, results))
                judged = proofs.judge_author_proofs({"app": "app", "other": "other"}, summary, lambda head: [], verified)
                self.assertFalse(judged["app"][0])
                self.assertTrue(judged["other"][0])

    @mock.patch.object(proofs, "MAX_CAPTURES_PER_FEATURE", 3)
    def test_summary_is_free_and_an_overflow_only_affects_its_own_feature(self):
        ws = self.workspace(lambda ref: None)
        with tempfile.TemporaryDirectory() as drop:
            write(os.path.join(drop, "app", "journey.txt"), b"UI\nplay\nwelcome")
            write(os.path.join(drop, "other", "journey.txt"), b"CLI\n$ app\nhello")
            image = harness.PIXEL_PNG
            write(os.path.join(drop, "app", "one.png"), image)
            write(os.path.join(drop, "app", "two.png"), image)
            for extra in (False, True):
                if extra:
                    write(os.path.join(drop, "app", "three.png"), image)
                results = [self.feature(drop, name) for name in ("app", "other")]
                got = proofs.publish_evidence(ws.git_dir, 7, drop, results, "agent", ws.push, head="abc")
                published = proofs.published_captures(ws.git_dir, got["commit"], [item["feature"] for item in results])
                self.assertEqual(len(published), 5)
                verified = proofs.verified_journeys(7, "abc", published, ["app", "other"])
                self.assertIn("other", verified)
                self.assertEqual("app" in verified, not extra)
                self.assertEqual("feature exceeds 3" in str(got["files"]), extra)

    @mock.patch.object(proofs, "MAX_CAPTURES", 4)
    def test_unrelated_fork_folders_do_not_consume_blob_reads_or_packet_space(self):
        ws = self.workspace(lambda ref: None)
        with tempfile.TemporaryDirectory() as drop, tempfile.TemporaryDirectory() as packet:
            for name in ("one", "two"):
                write(os.path.join(drop, name, "journey.txt"), b"CLI\n$ app\nhello")
            results = [self.feature(drop, name) for name in ("one", "two")]
            got = proofs.publish_evidence(ws.git_dir, 7, drop, results, "agent", ws.push, head="abc")
            def git(args, text=""):
                return gitutil.run(args, cwd=ws.git_dir, input_text=text).stdout.strip()
            empty = git(["hash-object", "-w", "--stdin"])
            folder = git(["mktree"], "100644 blob %s\tjourney.txt\n" % empty)
            extras = "".join("040000 tree %s\textra-%d\n" % (folder, i) for i in range(2000))
            tree = git(["mktree"], git(["ls-tree", got["commit"]]) + "\n" + extras)
            with mock.patch.object(gitutil, "run_bytes", wraps=gitutil.run_bytes) as reads:
                captures = proofs.published_captures(ws.git_dir, tree, ["one", "two"])
                self.assertEqual(reads.call_count, 3)
            self.assertEqual(sorted(proofs.verified_journeys(7, "abc", captures, ["one", "two"])), ["one", "two"])
            review.write_captures(packet, "author", captures)
            self.assertEqual(sorted(os.listdir(os.path.join(packet, "author"))), ["one", "two"])

    @mock.patch.object(proofs, "MAX_CAPTURES", 4)
    def test_total_cap_limits_collection_and_reads_even_with_many_expected_features(self):
        ws = self.workspace(lambda ref: None)
        with tempfile.TemporaryDirectory() as drop:
            names = ["feature%d" % i for i in range(10)]
            for name in names:
                write(os.path.join(drop, name, "journey.txt"), b"CLI\n$ app\nhello")
            results = [self.feature(drop, name) for name in names]
            got = proofs.publish_evidence(ws.git_dir, 7, drop, results, "agent", ws.push, head="abc")
            self.assertEqual(sum("evidence exceeds 4" in item.get("dropped", "") for item in got["files"]), 6)
            files = proofs.published_captures(ws.git_dir, got["commit"], names)
            self.assertEqual(sorted(proofs.verified_journeys(7, "abc", files, names)), names[:4])

    def test_the_only_recording_can_be_last_among_more_features_than_captures(self):
        ws = self.workspace(lambda ref: None)
        names = ["feature-%04d" % i for i in range(proofs.MAX_CAPTURES + 1)]
        last = names[-1]
        with tempfile.TemporaryDirectory() as drop, tempfile.TemporaryDirectory() as packet:
            write(os.path.join(drop, last, "journey.txt"), b"CLI\n$ app\nhello")
            got = proofs.publish_evidence(ws.git_dir, 7, drop, [self.feature(drop, last)], "agent", ws.push, head="abc")
            files = proofs.published_captures(ws.git_dir, got["commit"], names)
            self.assertEqual(proofs.verified_journeys(7, "abc", files, names), {last: (last, "CLI")})
            review.write_captures(packet, "author", files)
            self.assertTrue(os.path.isfile(os.path.join(packet, "author", last, "journey.txt")))

    def test_nul_records_keep_embedded_newlines_and_reject_incomplete_or_oversized_entries(self):
        raw = io.BytesIO(b"a\0b\ncd\0x\0")
        self.assertEqual(list(gitutil.nul_records(raw, 5)), ["a", "b\ncd", "x"])
        for bad in (b"abc", b"12345\0", b"ok\0abcde\0"):
            with self.assertRaises(errors.KitError):
                list(gitutil.nul_records(io.BytesIO(bad), 5))

    def test_quoted_log_names_leave_both_features_verified(self):
        ws = self.workspace(lambda ref: None)
        names = ["first", "second"]
        with tempfile.TemporaryDirectory() as drop:
            for name in names:
                write(os.path.join(drop, name, "journey.txt"), b"CLI\n$ app\nhello")
            logs = ['report "draft".log', "run\\notes.log", "run\t1.log", "test\nnext.log"]
            for filename in logs:
                write(os.path.join(drop, "first", filename), b"details")
            rows = [self.feature(drop, name) for name in names]
            got = proofs.publish_evidence(ws.git_dir, 7, drop, rows, "agent", ws.push, head="abc")
            files = proofs.published_captures(ws.git_dir, got["commit"], names)
            self.assertEqual([row["journey"] for row in rows], ["CLI", "CLI"])
            self.assertEqual(proofs.verified_journeys(7, "abc", files, names), {name: (name, "CLI") for name in names})
            for filename in logs:
                path = "first/" + filename
                self.assertEqual(gitutil.show_bytes(got["commit"], path, cwd=ws.git_dir), b"details")
                self.assertNotIn(path, files)

    @mock.patch.object(proofs, "MAX_EVIDENCE_ENTRIES", 12)
    def test_repeated_trees_stop_the_listing_and_discard_partial_results(self):
        ws = self.workspace(lambda ref: None)

        def git(args, text=""):
            return gitutil.run(args, cwd=ws.git_dir, input_text=text).stdout.strip()

        journey = git(["hash-object", "-w", "--stdin"], "CLI\n$ app\nhello")
        for leaf in ("", "100644 blob %s\tlog.txt\n" % journey):
            with self.subTest(leaf=leaf):
                nested = git(["mktree"], leaf)
                for _ in range(2):
                    nested = git(["mktree"], "".join("040000 tree %s\tf%d\n" % (nested, i) for i in range(20)))
                folder = git(["mktree"], "100644 blob %s\tjourney.txt\n040000 tree %s\tlogs\n" % (journey, nested))
                tree = git(["mktree"], "040000 tree %s\tapp\n" % folder)
                seen = []
                stream = gitutil.private_lines

                def counting_stream(*args, **kwargs):
                    for line in stream(*args, **kwargs):
                        seen.append(line)
                        yield line

                with mock.patch.object(gitutil, "private_lines", counting_stream), mock.patch.object(gitutil, "run_bytes") as reads:
                    captures = proofs.published_captures(ws.git_dir, tree, ["app"])
                reads.assert_not_called()
                self.assertEqual(len(seen), proofs.MAX_EVIDENCE_ENTRIES + 1)
                self.assertEqual(captures, {})

    @mock.patch.object(proofs, "MAX_EVIDENCE_ENTRIES", 2)
    def test_folder_and_journey_fit_the_listing_limit_before_and_after_adding_summary(self):
        ws = self.workspace(lambda ref: None)
        with tempfile.TemporaryDirectory() as drop:
            write(os.path.join(drop, "zip", "journey.txt"), b"CLI\n$ zip\nhello")
            got = proofs.publish_evidence(ws.git_dir, 7, drop, [self.feature(drop, "zip")], "agent", ws.push, head="abc")
            files = proofs.published_captures(ws.git_dir, got["commit"], ["zip"])
            self.assertEqual(proofs.verified_journeys(7, "abc", files, ["zip"]), {"zip": ("zip", "CLI")})

    def test_oversized_tree_record_cannot_leave_a_partial_journey(self):
        ws = self.workspace(lambda ref: None)
        with tempfile.TemporaryDirectory() as drop:
            write(os.path.join(drop, "app", "journey.txt"), b"CLI\n$ app\nhello")
            got = proofs.publish_evidence(ws.git_dir, 7, drop, [self.feature(drop, "app")], "agent", ws.push, head="abc")
            with mock.patch.object(proofs, "MAX_TREE_LINE_BYTES", 64):
                self.assertEqual(proofs.published_captures(ws.git_dir, got["commit"], ["app"]), {})

    def test_a_git_only_filename_rejects_the_journey_and_reports_unavailable_evidence(self):
        ws = self.workspace(lambda ref: None)

        def git(args, text=""):
            return gitutil.run(args, cwd=ws.git_dir, input_text=text).stdout.strip()

        with tempfile.TemporaryDirectory() as drop:
            write(os.path.join(drop, "app", "journey.txt"), b"UI\nplay\nwelcome")
            write(os.path.join(drop, "app", "screen.png"), harness.PIXEL_PNG)
            got = proofs.publish_evidence(ws.git_dir, 7, drop, [self.feature(drop, "app")], "agent", ws.push, head="abc")
        commit = got["commit"]
        entries = git(["ls-tree", commit + ":app"])
        image = git(["rev-parse", commit + ":app/screen.png"])
        for name in ("x" * 252 + ".png", "é" * 126 + ".png"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as packet:
                app = git(["mktree"], entries + "\n100644 blob %s\t%s\n" % (image, name))
                tree = git(["mktree"], git(["ls-tree", commit]).replace(git(["rev-parse", commit + ":app"]), app))
                files = proofs.published_captures(ws.git_dir, tree, ["app"])
                self.assertEqual(files, {})
                self.assertEqual(proofs.verified_journeys(7, "abc", files, ["app"]), {})
                review.write_packet(packet, "diff", "rules", "results", "body", author_evidence="claimed", author_files=files)
                self.assertFalse(os.path.exists(os.path.join(packet, "author")))
                with open(os.path.join(packet, "author-evidence.md")) as handle:
                    self.assertIn("evidence unavailable", handle.read())

    def test_capture_paths_count_bytes_and_reserve_space_for_the_packet(self):
        self.assertTrue(proofs.portable_capture_path("app/" + "x" * 251 + ".png"))
        self.assertTrue(proofs.portable_capture_path("app/" + "é" * 125 + "x.png"))
        for path in ("app/../file.png", "/app/file.png", 'app/bad"name.png', "app/.hidden/a.png", "app/a\\b.png",
                     "app/" + "a/" * 400 + "file.png", "app/" + "x" * 256 + "/file.png"):
            with self.subTest(path=path):
                self.assertFalse(proofs.portable_capture_path(path))

    def test_a_packet_write_failure_leaves_no_partial_source_and_the_other_source_still_works(self):
        captures = {"app/journey.txt": b"UI\nplay\nwelcome", "app/screen.png": harness.PIXEL_PNG}
        original = open

        def refuse_second_file(path, *args, **kwargs):
            if str(path).endswith("/runner/app/screen.png"):
                raise OSError("cannot create file")
            return original(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as packet:
            with mock.patch("builtins.open", refuse_second_file):
                review.write_packet(packet, "diff", "rules", "results", "body", author_files=captures, runner_files=captures)
            self.assertFalse(os.path.exists(os.path.join(packet, "runner")))
            self.assertTrue(os.path.isfile(os.path.join(packet, "author", "app", "screen.png")))
            with open(os.path.join(packet, "evidence.md")) as handle:
                self.assertIn("evidence unavailable", handle.read())
            with open(os.path.join(packet, "author-evidence.md")) as handle:
                self.assertNotIn("evidence unavailable", handle.read())

    def test_ui_commit_and_packet_contain_the_actual_recordings_for_that_feature(self):
        ws = self.workspace(lambda ref: None)
        with tempfile.TemporaryDirectory() as drop, tempfile.TemporaryDirectory() as packet:
            journey = b"UI\npress play\n" + b"visible\n" * 30
            image = harness.PIXEL_PNG
            audio = sample_wav()
            for name, data in (("journey.txt", journey), ("screen.png", image), ("recipient.wav", audio)):
                write(os.path.join(drop, "play", name), data)
            interface, digest = proofs.journey_snapshot("play", proofs.collect(drop, None))
            results = [dict(feature="Play", kind="feature", ok=True, evidence_dir="play", command="play",
                            journey=interface, capture=digest)]
            got = proofs.publish_evidence(ws.git_dir, 7, drop, results, "agent", ws.push, head="abc")
            files = proofs.published_captures(ws.git_dir, got["commit"], [item["feature"] for item in results])
            self.assertEqual(proofs.verified_journeys(7, "abc", files, ["Play"]), {"Play": ("play", "UI")})
            self.assertEqual(proofs.verified_journeys(8, "abc", files, ["Play"]), {})
            self.assertEqual(proofs.verified_journeys(7, "other", files, ["Play"]), {})
            for source in ("author", "runner"):
                review.write_captures(packet, source, files)
                for name, data in (("journey.txt", journey), ("screen.png", image), ("recipient.wav", audio)):
                    with open(os.path.join(packet, source, "play", name), "rb") as handle:
                        self.assertEqual(handle.read(), data)
            for name in ("journey.txt", "screen.png", "recipient.wav"):
                wrong = files.copy()
                original = wrong.pop("play/" + name)
                self.assertEqual(proofs.verified_journeys(7, "abc", wrong, ["Play"]), {})
                wrong["other/" + name] = original
                self.assertEqual(proofs.verified_journeys(7, "abc", wrong, ["Play"]), {})
                wrong["play/" + name] = original + b"replaced"
                self.assertEqual(proofs.verified_journeys(7, "abc", wrong, ["Play"]), {})

    def test_a_good_push_still_returns_the_commit_and_files(self):
        pushed = []
        ws = self.workspace(pushed.append)
        drop = tempfile.mkdtemp()
        write(os.path.join(drop, "f", "out.log"), b"ok")
        got = runner.publish_evidence(ws, 7, drop, [{"feature": "f", "ok": True}])
        self.assertEqual(pushed, ["+refs/kit/evidence/pr-7:refs/kit/evidence/pr-7"])
        self.assertEqual([f["path"] for f in got["files"]], ["f/out.log"])


if __name__ == "__main__":
    unittest.main()
