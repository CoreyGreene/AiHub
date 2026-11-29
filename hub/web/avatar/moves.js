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
//   held     things in a hand for a while: [{thing: "can" | "cloth", hand: "Right" | "Left", from, to (seconds),
//            drop: true (let go at `to`, it falls to the floor; else it goes), throw: [x, y, z] (m/s, her terms)}]
//   seconds  [least, most]: how long she does it on the desktop        chance   how often, against a walk (4)
//   reach    {hand, keys}: the same keys with that hand higher; on the desktop, she goes between the two as far as
//            fits what she reaches for (a Dock icon's top)
//   needs    "dock": beside a Dock icon; "trash": beside the Trash, when it has something in it; "corner": in a
//            corner of the screen, her back to its edge
//   emptiesTrashAt  seconds in: on the desktop, the Trash is emptied then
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
//   up: metres off the floor, her feet and all (a jump: 0.05 to 0.1 is a hop)

export const STAND = {
  pose: { Arms: [0.15, -1, 0.02], ForeArms: [0.06, -1, 0.2], fingers: 0.32 },
  sway: [{ bone: "Spine", tilt: 1.1, speed: 0.07 }, { bone: "Spine1", turn: 1.4, speed: 0.05, phase: 0.3 },
         { bone: "LeftForeArm", bend: 1.5, speed: 0.11 }, { bone: "RightForeArm", bend: 1.5, speed: 0.09, phase: 0.5 }],
};

const SIT_LEGS = { UpLegs: [0.16, 0.42, 1], Legs: [0.03, -0.6, 1] };
const BENT_OVER = { UpLegs: [0.07, -1, 0.3], Legs: [0, -1, -0.3], Feet: "flat", Hips: [38, 0, 0], Spine: [16, 0, 0],
                    Spine1: [12, 0, 0], Head: [8, 0, 0], Arms: [0.14, -1, 0.42], ForeArms: [-0.03, -1, 0.22],
                    fingers: 0.45 };
// polishing an icon: kneeling beside it, she rubs its face (the side you see) with a cloth under her left hand (the
// one nearer you as she faces left), like buffing the side of a car; her right hand rests on its top, steadying her.
// Sitting back on her heels for a small icon; kneeling up tall for a big one (the desktop blends the two to fit the
// icon: the move's `reach`)
const BUFF = { UpLegs: [0.14, -0.2, 1], Legs: [0.02, -0.05, -1], Feet: [0, 0.3, -1],
               Hips: [40, 0, 0], Spine: [14, 0, 0], Spine1: [8, 0, 0], Neck: [-14, 0, 0], Head: [-18, 0, 0],
               LeftArm: [0.08, -0.8, 0.6], LeftForeArm: [0, -0.2, 1], LeftHand: [0, 0, 1], LeftFingers: 0.08,
               RightArm: [-0.05, 0.2, 0.7], RightForeArm: [0.05, -0.65, 1], RightHand: [0, -0.73, 1], RightFingers: 0.15 };
const BUFF_HIGH = { UpLegs: [0.12, -1, 0.15], Legs: [0.02, -0.05, -1], Feet: [0, 0.3, -1],
                    Hips: [14, 0, 0], Spine: [8, 0, 0], Spine1: [4, 0, 0], Neck: [-6, 0, 0], Head: [-8, 0, 0],
                    LeftArm: [0.08, -0.55, 0.85], LeftForeArm: [0, -0.1, 1], LeftHand: [0, 0.05, 1], LeftFingers: 0.08,
                    RightArm: [-0.05, 0.8, 0.5], RightForeArm: [0.05, 0.5, 1], RightHand: [0, 0, 1], RightFingers: 0.15 };
// a can just pulled out of the Trash, held up in front of her face; held out to drop; drawn back to toss
const LOOK_AT = { RightArm: [-0.3, -0.8, 0.5], RightForeArm: [0.15, 0.5, 0.85], RightFingers: 0.55,
                  LeftArm: [0.6, -0.8, 0.1], LeftForeArm: [-0.6, 0.1, 0.4], LeftFingers: 0.4,
                  Spine2: [-2, -6, 0], Head: [14, -16, -10] };
// held out behind her, away from herself (on the desktop she's side-on: out to her side would be hidden behind her)
const HOLD_OUT = { RightArm: [-0.35, -0.6, -0.7], RightForeArm: [-0.25, -0.45, -0.85], RightFingers: 0.05,
                   LeftArm: [0.6, -0.8, 0.1], LeftForeArm: [-0.6, 0.1, 0.4], LeftFingers: 0.4,
                   Spine2: [0, 6, 0], Head: [4, 24, 4] };
const WIND_UP = { RightArm: [-0.35, 0.55, 0.75], RightForeArm: [-0.1, 0.85, -0.5], RightFingers: 0.55,
                  Spine1: [0, -6, 0], Spine2: [-6, -8, 0], Head: [0, 0, 0] };
const TOSS = { RightArm: [-0.3, 0.75, -0.55], RightForeArm: [-0.2, 0.5, -0.85], RightFingers: 0.05,
               Spine1: [0, 6, 0], Spine2: [-10, 6, 0], Head: [-6, 0, 0] };
const HOLDING = { RightFingers: 0.55 };
const DUST ={ Arms: [0.12, -0.85, 0.5], ForeArms: [-0.55, 0.05, 0.85], fingers: 0.05, Head: [8, 0, 0] };
const WHY = { Arms: [0.8, 0.12, 0.32], ForeArms: [0.55, 0.8, 0.3], fingers: 0.05, Spine2: [-5, 0, 0], Head: [-4, 0, 9] };

// picked up (double-click her): she looks up at the pointer, reaches for it and grabs it; then hangs from it by her
// right hand, her legs dangling and swinging (where she is then, and how she swings, is octavia.js's: these are poses)
const LOOK_UP = { Neck: [-10, 0, 0], Head: [-28, 0, 0], Spine2: [-4, 0, 0] };
const REACH = { ...LOOK_UP, RightArm: [-0.1, 1, 0.15], RightForeArm: [-0.05, 1, 0.1], RightHand: [0, 1, 0.1],
                RightFingers: 0.1, LeftArm: [0.25, -0.95, 0.1], LeftForeArm: [0.1, -0.9, 0.3] };
const HANG = { RightArm: [-0.06, 1, 0.04], RightForeArm: [-0.03, 1, 0.02], RightHand: [0, 1, 0.08], RightFingers: 0.8,
               LeftArm: [0.3, -0.95, 0.05], LeftForeArm: [0.15, -0.95, 0.25], LeftFingers: 0.35,
               Spine2: [-3, 0, 3], Neck: [-6, 0, 0], Head: [-16, -6, -4],
               UpLegs: [0.04, -1, 0.12], Legs: [0.01, -1, -0.14], Feet: [0, -0.8, 0.6] };

// let go: falling, arms flung up and out, knees a little bent, looking down; landing, a crouch with her arms out
const FALL = { Arms: [0.75, 0.5, 0.25], ForeArms: [0.45, 0.85, 0.2], fingers: 0.1, Head: [16, 0, 0], Spine2: [4, 0, 0],
               UpLegs: [0.08, -0.95, 0.3], Legs: [0.02, -0.92, -0.38], Feet: [0, -0.7, 0.7] };
const LAND = { UpLegs: [0.16, -0.42, 0.9], Legs: [0.04, -0.95, -0.3], Feet: "flat", Hips: [32, 0, 0], Spine: [10, 0, 0],
               Spine1: [4, 0, 0], Head: [-14, 0, 0], Arms: [0.55, -0.45, 0.7], ForeArms: [0.3, -0.15, 0.94], fingers: 0.2 };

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

  { name: "sit_corner", title: "Sit in the corner", needs: "corner", seconds: [30, 60], chance: 1,
    about: "Walks to a corner of the screen and sits with her back to its edge, knees up, arms round them.",
    keys: [{ t: 0, pose: { UpLegs: [0.12, 0.9, 0.42], Legs: [0, -0.95, -0.32], Feet: "flat", Hips: [-28, 0, 0],
                           Spine: [12, 0, 0], Spine1: [10, 0, 0], Spine2: [6, 0, 0], Head: [4, 0, 0],
                           Arms: [0.12, -0.45, 0.85], ForeArms: [-0.75, 0.05, 0.6], fingers: 0.45 } }],
    sway: [{ bone: "Head", turn: 24, speed: 0.05 }, { bone: "Head", bend: 5, speed: 0.08, phase: 0.3 },
           { bone: "Spine2", bend: 1.2, speed: 0.22 }] },

  { name: "shine", title: "Polish an icon", needs: "dock", seconds: [8, 11], chance: 1.5,
    about: "Kneels beside a Dock icon, one hand on its top, and rubs its face with a cloth, round and round; it sparkles.",
    held: [{ thing: "cloth", hand: "Left", from: 0.3 }],
    keys: [{ t: 0, pose: BUFF }],
    reach: { hand: "Left", keys: [{ t: 0, pose: BUFF_HIGH }] },
    // waxing circles on its face: the arm swings up and down from the shoulder while the elbow reaches in and out
    // a quarter turn later (her body keeps still, so the hand on top stays put)
    sway: [{ bone: "LeftArm", bend: 9, speed: 0.9 }, { bone: "LeftForeArm", bend: 16, speed: 0.9, phase: 0.25 },
           { bone: "Head", tilt: 4, speed: 0.45 }] },

  { name: "grab", title: "Grab the pointer", chance: 0, seconds: [1, 1],
    about: "Looks up at the pointer, reaches for it and grabs it. Only when you double-click her.",
    keys: [{ t: 0.3, pose: LOOK_UP }, { t: 0.65, pose: REACH }, { t: 0.85, pose: { ...REACH, RightFingers: 0.8 } }] },

  { name: "hang", title: "Hang from the pointer", chance: 0, seconds: [60, 60],
    about: "Hangs from the pointer by one hand, legs dangling, while you carry her. Only when you've picked her up.",
    keys: [{ t: 0, pose: HANG }],
    sway: [{ bone: "LeftUpLeg", bend: 9, speed: 0.6 }, { bone: "RightUpLeg", bend: 9, speed: 0.6, phase: 0.45 },
           { bone: "LeftLeg", bend: 10, speed: 0.6, phase: 0.15 }, { bone: "RightLeg", bend: 10, speed: 0.6, phase: 0.6 },
           { bone: "Head", turn: 12, speed: 0.15 }] },

  { name: "fall", title: "Fall", chance: 0, seconds: [3, 3],
    about: "Falls, arms flung up. Only when you let go of her.",
    keys: [{ t: 0, pose: FALL }],
    sway: [{ bone: "LeftArm", bend: 18, speed: 2.4 }, { bone: "RightArm", bend: 18, speed: 2.4, phase: 0.5 },
           { bone: "LeftUpLeg", bend: 10, speed: 1.8, phase: 0.2 }, { bone: "RightUpLeg", bend: 10, speed: 1.8, phase: 0.7 }] },

  { name: "land", title: "Land", chance: 0, seconds: [1, 1],
    about: "Lands in a crouch, arms out, and stands up. Only after a fall.",
    keys: [{ t: 0, pose: LAND }] },

  { name: "empty_trash", title: "Empty the Trash", needs: "trash", chance: 0, seconds: [8.4, 8.4], emptiesTrashAt: 5,
    about: "Rummages in the Trash, pulls out a can and drops it, empties the Trash and dusts off her hands. Only when "
      + "you ask (on the desktop it really empties it, at 5 seconds).",
    held: [{ thing: "can", hand: "Right", from: 1.4, to: 3.15, drop: true }],
    keys: [{ t: 0, pose: BENT_OVER }, { t: 1.4, pose: { ...BENT_OVER, ...HOLDING } }, { t: 2.1, pose: LOOK_AT },
           { t: 2.8, pose: LOOK_AT }, { t: 3.1, pose: HOLD_OUT }, { t: 3.5, pose: HOLD_OUT }, { t: 4, pose: BENT_OVER },
           { t: 5.3, pose: BENT_OVER }, { t: 5.9, pose: {} }, { t: 6.3, pose: DUST }, { t: 7.5, pose: DUST }, { t: 8.2, pose: {} }],
    sway: [{ bone: "LeftForeArm", bend: 16, speed: 0.8, to: 1.4 }, { bone: "RightForeArm", bend: 16, speed: 0.7, phase: 0.4, to: 1.4 },
           { bone: "Head", turn: 16, speed: 0.27, to: 1.4 }, { bone: "Head", tilt: 8, speed: 0.6, from: 2.1, to: 2.8 },
           { bone: "LeftForeArm", bend: 16, speed: 0.8, from: 4, to: 5.3 }, { bone: "RightForeArm", bend: 16, speed: 0.7, phase: 0.4, from: 4, to: 5.3 },
           { bone: "LeftForeArm", turn: 12, speed: 3, from: 6.3, to: 7.5 }, { bone: "RightForeArm", turn: 12, speed: 3, phase: 0.5, from: 6.3, to: 7.5 }] },

  { name: "trash", title: "Look in the Trash", needs: "trash", faceYouAt: 7.1, seconds: [10.4, 10.4], chance: 1,
    about: "Rummages, pulls out a soda can, looks at it and drops it; another she tosses over her shoulder; then she "
      + "turns to you, arms up: \"empty it!\"",
    held: [{ thing: "can", hand: "Right", from: 1.6, to: 3.6, drop: true },
           { thing: "can", hand: "Right", from: 5.6, to: 6.45, drop: true, throw: [0, 2.2, -0.45] }],
    keys: [{ t: 0, pose: BENT_OVER }, { t: 1.6, pose: { ...BENT_OVER, ...HOLDING } }, { t: 2.4, pose: LOOK_AT },
           { t: 3.2, pose: LOOK_AT }, { t: 3.6, pose: HOLD_OUT }, { t: 4.1, pose: HOLD_OUT }, { t: 4.7, pose: BENT_OVER },
           { t: 5.6, pose: { ...BENT_OVER, ...HOLDING } }, { t: 6.15, pose: WIND_UP }, { t: 6.5, pose: TOSS },
           { t: 7, pose: {} }, { t: 7.6, pose: WHY }, { t: 9.6, pose: WHY }, { t: 10.3, pose: {} }],
    sway: [{ bone: "LeftForeArm", bend: 16, speed: 0.8, to: 1.6 }, { bone: "RightForeArm", bend: 16, speed: 0.7, phase: 0.4, to: 1.6 },
           { bone: "Head", turn: 16, speed: 0.27, to: 1.6 }, { bone: "Head", tilt: 8, speed: 0.6, from: 2.4, to: 3.2 },
           { bone: "LeftForeArm", bend: 16, speed: 0.8, from: 4.7, to: 5.6 }, { bone: "RightForeArm", bend: 16, speed: 0.7, phase: 0.4, from: 4.7, to: 5.6 },
           { bone: "LeftForeArm", bend: 6, speed: 1, from: 7.6, to: 9.6 }, { bone: "RightForeArm", bend: 6, speed: 1, from: 7.6, to: 9.6 }] },
];
