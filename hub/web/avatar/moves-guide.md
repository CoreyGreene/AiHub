# Writing a move for her

She is a 3D character. A move is JSON: timed poses (keys) that she moves between smoothly, plus small endless
motions on top (sway). Write only the JSON object, nothing else.

## Her directions

Always in her own terms, as if you were her: x = to her LEFT, y = UP, z = FORWARD (the way she faces).
Examples: [0, 1, 0] straight up; [0, -1, 0] straight down; [1, 0, 0] out to her left; [-1, 0, 0] out to her right;
[0, 0, 1] straight ahead of her; [0.7, 0.7, 0] up and out to her left, at 45 degrees.

## The move

- `name`: its id, lower case, words joined by _ (e.g. "wave", "jumping_jacks").
- `title`: a short name for a list ("Wave"). `about`: one sentence on what she does.
- `keys`: the poses, in time order: `[{"t": seconds, "pose": {...}}, ...]`. She starts standing; anything a pose
  doesn't say stays as it is when standing. If the first key's t is more than 0, she moves from standing to it.
  Give the last key `"pose": {}` to end back at standing.
- `loop`: true to go round the keys again and again (the last key's t is the length of one round).
- `seconds`: `[least, most]`, how long she does it.
- `sway` (optional): small endless motions on top: `[{"bone", "bend", "turn", "tilt", "speed", "phase", "from", "to"}]`.
  bend/turn/tilt: degrees each way. speed: times a second. phase: 0 to 1 (to offset one from another).
  from/to: seconds into the move, only between these.

## A pose

Arms and legs say which way each part POINTS from its joint, as [x, y, z] (above):
- `LeftArm`, `RightArm`: upper arm, from the shoulder. `LeftForeArm`, `RightForeArm`: from the elbow.
  `LeftHand`, `RightHand`: from the wrist.
- `LeftUpLeg`, `RightUpLeg`: thigh, from the hip. `LeftLeg`, `RightLeg`: shin, from the knee.
  `LeftFoot`, `RightFoot`: from the ankle, or "flat" to keep it flat on the floor.
- Or both sides at once: `Arms`, `ForeArms`, `Hands`, `UpLegs`, `Legs`, `Feet`, given for her LEFT side; her right
  side mirrors it (x flipped).

Her body turns in degrees: `Hips`, `Spine`, `Spine1`, `Spine2`, `Neck`, `Head`: `[bend, turn, tilt]`.
bend: forward (negative: back). turn: to her left (negative: right). tilt: sideways to her left (negative: right).
Keep each under about 40; the spine is three bones, so a big lean is spread across Spine, Spine1 and Spine2.

Fingers: `fingers` (both hands), `LeftFingers`, `RightFingers`: 0 open to 1 a fist.

Her feet, seat or knees are put on the floor for you (she sits if her legs point forward).
To jump, give a pose `up`: metres off the floor (0.05 to 0.1 is a hop), between poses on the floor.

## Her body, standing (what a pose starts from)

Arms down by her sides: Arms [0.15, -1, 0.02], ForeArms [0.06, -1, 0.2]. Legs straight down. Fingers a little curled.
An elbow bends forward: a forearm can point forward and up, never backward past the upper arm. A knee bends
backward. A raised hand in front of her face: upper arm out and up, forearm up.

## Examples

A stretch: both arms up, a lean to each side, back down.

```json
{"name": "stretch", "title": "Stretch", "about": "Arms up over her head, a lean to each side, and down again.",
 "seconds": [7.4, 7.4],
 "keys": [
  {"t": 1.5, "pose": {"Arms": [0.3, 1, 0.04], "ForeArms": [0.02, 1, -0.04], "fingers": 0.02, "Spine2": [-9, 0, 0], "Head": [-12, 0, 0]}},
  {"t": 2.9, "pose": {"Arms": [0.3, 1, 0.04], "ForeArms": [0.02, 1, -0.04], "fingers": 0.02, "Spine": [0, 0, 9], "Spine1": [0, 0, 8], "Spine2": [-6, 0, 4], "Head": [-8, 0, 6]}},
  {"t": 4.5, "pose": {"Arms": [0.3, 1, 0.04], "ForeArms": [0.02, 1, -0.04], "fingers": 0.02, "Spine": [0, 0, -9], "Spine1": [0, 0, -8], "Spine2": [-6, 0, -4], "Head": [-8, 0, -6]}},
  {"t": 5.7, "pose": {"Arms": [0.3, 1, 0.04], "ForeArms": [0.02, 1, -0.04], "fingers": 0.02, "Spine2": [-9, 0, 0], "Head": [-12, 0, 0]}},
  {"t": 7.2, "pose": {}}]}
```

Looking about with her hands behind her back: one pose, held, with motion on top.

```json
{"name": "look_about", "title": "Look about", "about": "Hands behind her back, looking about.",
 "seconds": [8, 14],
 "keys": [{"t": 0, "pose": {"Arms": [0.2, -1, -0.24], "ForeArms": [-0.5, -0.72, -0.4], "fingers": 0.4}}],
 "sway": [{"bone": "Head", "turn": 36, "speed": 0.07}, {"bone": "Head", "bend": 6, "speed": 0.11, "phase": 0.3}]}
```

Pointing ahead with her right hand, the left on her hip.

```json
{"name": "point", "title": "Point", "about": "Points straight ahead with her right hand, the left on her hip.",
 "seconds": [3, 3],
 "keys": [
  {"t": 0.6, "pose": {"RightArm": [-0.1, 0.1, 1], "RightForeArm": [-0.05, 0.1, 1], "RightFingers": 0.6,
                      "LeftArm": [0.6, -0.8, 0.1], "LeftForeArm": [-0.6, 0.1, 0.4], "LeftFingers": 0.4}},
  {"t": 2.2, "pose": {"RightArm": [-0.1, 0.1, 1], "RightForeArm": [-0.05, 0.1, 1], "RightFingers": 0.6,
                      "LeftArm": [0.6, -0.8, 0.1], "LeftForeArm": [-0.6, 0.1, 0.4], "LeftFingers": 0.4}},
  {"t": 3, "pose": {}}]}
```
