# Noodle

Noodle is an expressive robot desk lamp you can run in a browser simulator. Ask it to nod and it dips its shade. Ask it to look shy and it folds its arm, dims the bulb, then peeks back up. The lamp moves in 3D on screen. For conversation and face detection, it uses the microphone, speaker, and webcam on the computer running the simulator.

<img src="robot_sdk/models/lamp/dummy-lamp.png" width="420" alt="Noodle’s 3D model, a white articulated desk lamp with its lit shade tilted forward">

## What can Noodle do?

- **Aim the light.** Click a mug in the webcam preview and watch the arm turn its beam toward that spot. Use the arrow keys to fine-tune where it lands. [Try webcam aiming](#aim-at-a-webcam-target)
- **Move and light up.** Noodle looks around when idle. Trigger a gesture, set the bulb color, or play a dance with synchronized motion and light.
- **Talk and gesture.** With OpenAI voice enabled, ask “What’s your name?” or “Can you nod?” and watch the lamp respond.
- **Notice a visitor.** With a webcam connected, Noodle detects when a face appears. Face detection runs locally. With one frontal face in view, Noodle turns toward its position in the webcam image, blinks, and returns to rest when its joints and light are available. With voice active, it can also say hello.
- **Show what it’s doing.** The browser’s **Request trace** shows which behaviors ran. **Resources** shows which behavior controls the joints, light, or speaker.

Noodle can watch for a visitor, carry on a conversation, and nod at the same time. Each behavior has its own run, so ending the conversation can leave the camera watching. The robot profile decides which behaviors an encounter can start. [Why behaviors run independently](docs/behavior-model.md#why-behaviors-run-independently)

## Run the simulator

For the visual simulator, use Python 3.10, Node.js with npm, and a browser with WebGL 2. This mode runs without an OpenAI key, webcam, microphone, or speaker.

```sh
git clone https://github.com/Sakshee5/robot-lamp-noodle.git
cd robot-lamp-noodle
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix sim ci
.venv/bin/python -m runtime --profile lamp --no-voice --camera none --microphone none --speaker none
```

Open [the simulator](http://127.0.0.1:8765). Select **Nod** in **Behaviors** or run the command below in a second terminal. Watch the shade dip, then find `nod` in **Request trace**.

```sh
curl -sS http://127.0.0.1:8765/api/v1/actions/run_behavior \
  -H 'Content-Type: application/json' -d '{"name":"nod"}'
```

## Aim at a webcam target

Start the runtime with the laptop webcam and open the simulator. Click **Show webcam**, hold a mug in view and click it. The white ring marks your selection. The glow shows where the moving shade’s beam intersects the simulated working plane. Once the beam arrives, aiming finishes and frees the joints. Use the arrow keys to nudge the selected target by 5% of the image width or height. With no selection, the same keys pan or tilt the shade 5° from its current pose. The grid also works with the webcam off.

```sh
.venv/bin/python -m runtime --profile lamp --no-voice --microphone none --speaker none
```

On Windows, run this in PowerShell. The default Windows camera index is `0`. Try `--camera 1` if a different camera opens.

```powershell
.\.venv\Scripts\python.exe -m runtime --profile lamp --no-voice --camera 0 --microphone none --speaker none
```

For an Intel RealSense D435 on Windows, use `--camera realsense-d435`. This opens the D435 RGB module by name and requires `ffmpeg` on PATH.

The unmirrored preview uses the runtime’s host camera. A click gives the lamp a direction. To give it a distance too, the simulator treats the mug as if it were 60 cm in front of the lens. Try holding it roughly that far away. The assumed 62° field of view spans 31° to either side of center, so the preview covers about 72 cm across at that distance. A selected point stays fixed when the mug moves. Aiming preserves the LED setting.

With voice enabled, try “shine light on my face,” then “a little left.” Face selection uses local frontal-face detection. For one-shot visual selection beyond the local detector’s tabletop classes, start with `--visual-grounding` and voice enabled. This makes a webcam snapshot available to the OpenAI voice delegate on an explicit visual request. The preview and click controls work without an API key. To run the voice demo with your API key configured:

```sh
.venv/bin/python -m runtime --profile lamp --visual-grounding
```

Add `--debug-face` to print frontal face counts, profile checks, and raw OpenCV cascade weights in the terminal. These weights measure classifier strength on its own scale. The background detector prints a sample up to once per second and logs immediately when it emits `face_alert` or becomes ready for a new encounter. Each explicit `locate_face` call also logs its result.

## Follow a tabletop object

Install the project requirements and download the pinned YOLO26n ONNX Community export once from the project root. The runtime loads the model locally when a webcam is configured. It can track objects such as a mug, bottle, book, laptop, keyboard, or cell phone.

```sh
.venv/bin/python -m pip install -r requirements.txt
mkdir -p assets/models
curl -fL https://huggingface.co/onnx-community/yolo26n-ONNX/resolve/cd2cb0e76124680e4c848d3fc49fdba7ecaf1d32/onnx/model.onnx -o assets/models/yolo26n.download
echo 'cda08d9440217e243e075ee839f40383c59b3f973e493f9f6c7452922a69436e  assets/models/yolo26n.download' | sha256sum -c - && mv assets/models/yolo26n.download assets/models/yolo26n.onnx
.venv/bin/python -m runtime --profile lamp
```

With voice enabled, say “shine a light on the book” and slide the book across the webcam view. If two books are visible, specify “the left book.” Ask for a dance while following, then watch the beam return to the book’s current position. Say “stop following” to release the joints. The local detector works with the preview closed and with visual grounding off. The current aiming geometry assumes a fixed webcam and a working distance of 60 cm.

To try the same behavior with voice off, start the runtime with `--no-voice` and send this request while a mug is visible.

```sh
curl -sS http://127.0.0.1:8765/api/v1/actions/run_behavior \
  -H 'Content-Type: application/json' -d '{"name":"follow_object","arguments":{"object":"mug"}}'
```

Use `--object-model PATH` to load this export from another location. Embedded callers pass `object_model=path` to `lamp_profile` and call `runtime.launch()`. [Model card and weights](https://huggingface.co/onnx-community/yolo26n-ONNX/tree/cd2cb0e76124680e4c848d3fc49fdba7ecaf1d32)

Add `--debug-yolo` to print YOLO detections in the terminal up to once per second. Each line includes the five strongest distinct winning labels, any additional labels accepted for tracking, and the best cell phone score across all boxes. Scores below the 50% tracking cutoff are visible. If another label wins the strongest phone candidate's box, the log includes that label and its score.

## Enable voice

You need a microphone, a speaker, internet access, and an OpenAI API key with access to the models configured in the [voice session](voice_harness/live.py). During a voice session, the runtime streams microphone audio to OpenAI. On Debian or Ubuntu, install `libportaudio2` for audio. Install `libflite1` if you also want the separate local `speak` behavior.

When you run `python -m runtime`, Noodle loads `.env` from the project root. Add `OPENAI_API_KEY=your-key-here` to that file. Git ignores the file, and an `OPENAI_API_KEY` already set in your shell takes precedence. You can also supply the key directly from your shell.

- **For this Bash session**, run `read -rsp 'OpenAI API key: ' OPENAI_API_KEY; echo`, paste the key at the prompt, then run `export OPENAI_API_KEY`. The key stays out of your shell history.
- **For future Bash sessions**, add `export OPENAI_API_KEY='your-key-here'` to `~/.bashrc`. If it’s already there, just open a new Bash terminal or run `source ~/.bashrc`.
- **If you keep it in an environment file**, put `export OPENAI_API_KEY='your-key-here'` in a private file outside the repository and run `source /path/to/your.env` in the launch shell. The runtime reads the exported variable directly.

Stop the visual-only server with Ctrl+C. From the project root in the shell with the key, start voice using your default microphone and speaker. Wait for `GPT-Live connected`, open the simulator, and ask Noodle to nod.

```sh
.venv/bin/python -m runtime --profile lamp --camera none
```

To enable face detection too, omit `--camera none`. The default Linux webcam is `/dev/video0`.

## Documentation

| I want to… | Read |
|---|---|
| Understand why Noodle is a lamp robot and where the project is headed | [Project vision](docs/project-vision.md) |
| Understand behaviors, capabilities, resources, and profiles through one greeting | [How behaviors work](docs/behavior-model.md) |
| Look up a lamp behavior, its resource claims, or its gesture timing | [Lamp behavior reference](docs/behaviors.md) |
| Send a command, configure triggers or devices, or inspect a run | [Runtime guide](docs/runtime-guide.md) |
| Trace a run through the code or add a robot adapter | [Runtime architecture](docs/architecture.md) |

To run the tests from the project root, use `.venv/bin/python -m unittest discover -s tests -v`.
