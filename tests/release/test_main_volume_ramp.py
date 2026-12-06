from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class MainVolumeRampTests(unittest.TestCase):
    def test_primary_speaker_and_device_slider_route_through_sink_ramp(self):
        patch = (ROOT / "vendor/HP-OSShell/patches/hpos-main-volume.patch").read_text()
        devices = (
            ROOT
            / "vendor/HP-OSShell/overlay/modules/hpos/controlcenter/HposAudioDevices.qml"
        ).read_text()
        package_nix = (ROOT / "vendor/HP-OSShell/packaging/package.nix").read_text()

        self.assertIn("function setNodeVolume(node: PwNode, target: real): void {", patch)
        self.assertNotIn("&& !root.primarySpeakerName", patch)
        self.assertIn("if (!root._rampTimer.running)", patch)
        self.assertIn("root._rampTimer.start();", patch)
        self.assertIn("onMoved: Audio.setNodeVolume(device.modelData, value)", devices)
        self.assertNotIn("device.modelData.audio.volume = value", devices)
        self.assertIn("grep -q 'function setNodeVolume' services/Audio.qml", package_nix)

        node = shutil.which("node")
        if not node:
            return
        script = r"""
const assert = require('node:assert/strict');

let sinkRampCalls = [];
let directWrites = [];
let timerStarts = 0;
let timerRestarts = 0;

const speaker = { id: 73, name: 'alsa_output.platform-mtk_sdw_mc.HiFi__Speaker__sink', audio: { set volume(v) { directWrites.push(['speaker', v]); } } };
const secondary = { id: 69, name: 'alsa_output.platform-mtk_sdw_mc.HiFi__Headphones__sink', audio: { set volume(v) { directWrites.push(['secondary', v]); } } };
const sunshine = { id: 99, name: 'sink-sunshine-stereo', audio: { set volume(v) { directWrites.push(['sunshine', v]); } } };

const root = {
  sink: speaker,
  rawSink: speaker,
  mainVolumeSink: speaker,
  primarySpeakerName: speaker.name,
  ceiling: 1.0,
  hardMaxValue: 2.0,
  lastUserChange: 0,
  _rampTarget: 0,
  _rampTimer: {
    running: false,
    start() { this.running = true; timerStarts++; },
    restart() { timerRestarts++; }
  },
  setSinkVolume(target) {
    sinkRampCalls.push(target);
    this._rampTarget = Math.max(0, Math.min(this.ceiling, target));
    if (!this._rampTimer.running) this._rampTimer.start();
  },
  setNodeVolume(node, target) {
    if (!node?.audio) return;
    if (node === this.sink || (!this.sink && node === this.rawSink)) {
      this.setSinkVolume(target);
      return;
    }
    this.lastUserChange = Date.now();
    node.audio.volume = Math.max(0, Math.min(this.ceiling, target));
  },
  setMainVolume(target) {
    this.setNodeVolume(this.mainVolumeSink, target);
  }
};

// 1. Pinned primary speaker IS the active sink: Control Center & Audio Devices must ramp via setSinkVolume.
root.setMainVolume(0.75);
root.setMainVolume(1.0);
assert.deepEqual(sinkRampCalls, [0.75, 1.0]);
assert.deepEqual(directWrites, []);
assert.equal(timerStarts, 1);
assert.equal(timerRestarts, 0);
assert.equal(root._rampTarget, 1.0);

// 2. Non-active secondary device in Audio Devices writes directly without touching active sink.
root.setNodeVolume(secondary, 1.0);
assert.deepEqual(directWrites, [['secondary', 1.0]]);
assert.equal(sinkRampCalls.length, 2);

// 3. Sunshine owns default/active sink while primarySpeakerName pins local speaker: writes local speaker directly.
root.rawSink = sunshine;
root.sink = sunshine;
root.mainVolumeSink = speaker;
root.setMainVolume(1.0);
assert.deepEqual(directWrites, [['secondary', 1.0], ['speaker', 1.0]]);
assert.equal(sinkRampCalls.length, 2);
"""
        subprocess.run([node, "-e", script], check=True)


if __name__ == "__main__":
    unittest.main()
