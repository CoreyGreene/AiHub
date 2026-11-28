// Her moves, as plain data: what she does on her own (sit, read, stretch...). activities.js plays them.
// A move added later (a JSON file in her models folder's "moves" folder, see hub/avatar.py) is written the same way.
//
// A move:
//   name     its id (lower case, no spaces)             title, about   for the Animations list
//   keys     [{t: seconds, pose: {...}}, ...] in order. She starts from standing, moves from key to key (easing in
//            and out), and holds the last one. One key at t 0 = one pose, held.
//   loop     true: after the last key, go round to the first again (the last key's t is the length)
//   sway     small endless motions on top: [{bone, bend, turn, tilt (degrees each way), speed (times a second),
//            phase (0..1), from, to (seconds: only between these)}]
//   prop     "book": a book in her hands
//   seconds  [least, most]: how long she does it on the desktop        chance   how often, against a walk (4)
//   needs    "dock": beside a Dock icon; "trash": beside the Trash, when it has something in it
//   face     "away": her back to you       faceYouAt   seconds in, she turns to you
//
// A pose says where her body parts point, in her own terms: x = her left, y = up, z = the way she faces.
// Anything not said stays as when standing. Her feet (or seat, or knees) are put on the floor for you.
//   Arms, ForeArms, Hands, UpLegs (thighs), Legs (shins), Feet: [x, y, z], the way that part points, from its joint.
//     Given for her LEFT side; her right mirrors it. Or one side only: LeftArm, RightForeArm, LeftUpLeg...
//     Feet: "flat" keeps them flat on the floor.
//   Hips, Spine, Spine1, Spine2, Neck, Head: [bend, turn, tilt] in degrees: bend forward, turn to her left,
//     tilt to her left (negative: back, right, right). Legs and arms keep pointing where the pose says.
//   fingers (or LeftFingers, RightFingers): 0 open ... 1 a fist

export const STAND = {
  pose: { Arms: [0.15, -1, 0.02], ForeArms: [0.06, -1, 0.2], fingers: 0.32 },
  sway: [{ bone: "Spine", tilt: 1.1, speed: 0.07 }, { bone: "Spine1", turn: 1.4, speed: 0.05, phase: 0.3 },
         { bone: "LeftForeArm", bend: 1.5, speed: 0.11 }, { bone: "RightForeArm", bend: 1.5, speed: 0.09, phase: 0.5 }],
};

const SIT_LEGS = { UpLegs: [0.16, 0.42, 1], Legs: [0.03, -0.6, 1] };
const SQUAT = { UpLegs: [0.22, -0.12, 1], Legs: [-0.03, -1, -0.6], Feet: "flat" };
const BENT_OVER = { UpLegs: [0.07, -1, 0.3], Legs: [0, -1, -0.3], Feet: "flat", Hips: [38, 0, 0], Spine: [16, 0, 0],
                    Spine1: [12, 0, 0], Head: [8, 0, 0], Arms: [0.14, -1, 0.42], ForeArms: [-0.03, -1, 0.22],
                    fingers: 0.45 };
const DUST = { Arms: [0.12, -0.85, 0.5], ForeArms: [-0.55, 0.05, 0.85], fingers: 0.05, Head: [8, 0, 0] };
const WHY = { Arms: [0.8, 0.12, 0.32], ForeArms: [0.55, 0.8, 0.3], fingers: 0.05, Spine2: [-5, 0, 0], Head: [-4, 0, 9] };

export const MOVES = [
  { name: "sit", title: "Sit on the floor", seconds: [30, 60], chance: 1,
    about: "Leans back on her hands, legs out, looking about. On her own, now and then.",
    keys: [{ t: 0, pose: { ...SIT_LEGS, Hips: [-14, 0, 0], Spine: [6, 0, 0], Spine2: [5, 0, 0],
                           Arms: [0.42, -0.8, -0.5], ForeArms: [0.24, -1, -0.26], fingers: 0.12 } }],
    sway: [{ bone: "Head", turn: 26, speed: 0.045 }, { bone: "Head", bend: 5, speed: 0.07, phase: 0.2 },
           { bone: "Spine1", turn: 4, speed: 0.045, phase: 0.1 }, { bone: "Spine2", bend: 1.2, speed: 0.22 }] },

  { name: "read", title: "Read a book", prop: "book", seconds: [40, 70], chance: 1,
    about: "Sits with a book open in her hands; a page turns every 7 seconds.",
    keys: [{ t: 0, pose: { UpLegs: [0.14, 0.9, 1], Legs: [0.02, -0.68, 1], Feet: "flat", Hips: [-10, 0, 0], Spine: [9, 0, 0],
                           Spine2: [8, 0, 0], Neck: [10, 0, 0], Head: [20, 0, 0], Arms: [0.3, -0.9, 0.3],
                           ForeArms: [-0.34, 0.42, 1], fingers: 0.5 } }],
    sway: [{ bone: "Head", turn: 5, speed: 0.14 }, { bone: "Spine2", bend: 1.2, speed: 0.22 }] },

  { name: "stretch", title: "Stretch", seconds: [7.4, 7.4], chance: 1,
    about: "Arms up over her head, a lean to each side, and down again.",
    keys: [{ t: 1.5, pose: { Arms: [0.3, 1, 0.04], ForeArms: [0.02, 1, -0.04], fingers: 0.02, Spine2: [-9, 0, 0],
                             Head: [-12, 0, 0] } },
           { t: 2.9, pose: { Arms: [0.3, 1, 0.04], ForeArms: [0.02, 1, -0.04], fingers: 0.02, Spine: [0, 0, 9],
                             Spine1: [0, 0, 8], Spine2: [-6, 0, 4], Head: [-8, 0, 6] } },
           { t: 4.5, pose: { Arms: [0.3, 1, 0.04], ForeArms: [0.02, 1, -0.04], fingers: 0.02, Spine: [0, 0, -9],
                             Spine1: [0, 0, -8], Spine2: [-6, 0, -4], Head: [-8, 0, -6] } },
           { t: 5.7, pose: { Arms: [0.3, 1, 0.04], ForeArms: [0.02, 1, -0.04], fingers: 0.02, Spine2: [-9, 0, 0],
                             Head: [-12, 0, 0] } },
           { t: 7.2, pose: {} }] },

  { name: "look_away", title: "Look away", face: "away", seconds: [8, 14], chance: 1,
    about: "Her back to you, hands behind her, looking about. (Turned around here.)",
    keys: [{ t: 0, pose: { Arms: [0.2, -1, -0.24], ForeArms: [-0.5, -0.72, -0.4], fingers: 0.4, Spine2: [-3, 0, 0] } }],
    sway: [{ bone: "Head", turn: 36, speed: 0.07 }, { bone: "Head", bend: 6, speed: 0.11, phase: 0.3 },
           { bone: "Spine", tilt: 2, speed: 0.08 }] },

  { name: "shine", title: "Polish an icon", needs: "dock", seconds: [7, 10], chance: 1.5,
    about: "Crouches and rubs in little circles. On the desktop: beside a Dock icon.",
    keys: [{ t: 0, pose: { ...SQUAT, Hips: [20, 0, 0], Spine: [8, 0, 0], Head: [6, 0, 0],
                           RightArm: [-0.1, -0.9, 0.6], RightForeArm: [0.02, -0.8, 0.7], RightFingers: 0.15,
                           LeftArm: [0.25, -1, 0.05], LeftForeArm: [-0.05, -0.15, 1], LeftFingers: 0.35 } }],
    sway: [{ bone: "RightForeArm", bend: 9, speed: 1.5 }, { bone: "RightForeArm", turn: 9, speed: 1.5, phase: 0.25 },
           { bone: "RightArm", bend: 4, speed: 1.5, phase: 0.1 }, { bone: "Head", tilt: 5, speed: 0.3 }] },

  { name: "empty_trash", title: "Empty the Trash", needs: "trash", chance: 0, seconds: [6.2, 6.2],
    about: "Rummages in the Trash, empties it, and dusts off her hands. Only when you ask (on the desktop it really "
      + "empties it, at 3.4 seconds).",
    keys: [{ t: 0, pose: BENT_OVER }, { t: 3.2, pose: BENT_OVER }, { t: 3.9, pose: {} }, { t: 4.3, pose: DUST },
           { t: 5.5, pose: DUST }, { t: 6.1, pose: {} }],
    sway: [{ bone: "LeftForeArm", bend: 16, speed: 0.8, to: 3.2 }, { bone: "RightForeArm", bend: 16, speed: 0.7, phase: 0.4, to: 3.2 },
           { bone: "Head", turn: 16, speed: 0.27, to: 3.2 },
           { bone: "LeftForeArm", turn: 12, speed: 3, from: 4.3, to: 5.5 }, { bone: "RightForeArm", turn: 12, speed: 3, phase: 0.5, from: 4.3, to: 5.5 }] },

  { name: "trash", title: "Look in the Trash", needs: "trash", faceYouAt: 3.5, seconds: [7, 7], chance: 1,
    about: "Rummages, turns to you, arms up: \"empty it!\" Plays again every 8 s.",
    keys: [{ t: 0, pose: BENT_OVER }, { t: 3.3, pose: BENT_OVER }, { t: 3.9, pose: {} }, { t: 4.4, pose: WHY },
           { t: 6.3, pose: WHY }, { t: 7, pose: {} }],
    sway: [{ bone: "LeftForeArm", bend: 16, speed: 0.8, to: 3.3 }, { bone: "RightForeArm", bend: 16, speed: 0.7, phase: 0.4, to: 3.3 },
           { bone: "Head", turn: 16, speed: 0.27, to: 3.3 },
           { bone: "LeftForeArm", bend: 6, speed: 1, from: 4.4, to: 6.3 }, { bone: "RightForeArm", bend: 6, speed: 1, from: 4.4, to: 6.3 }] },
];
