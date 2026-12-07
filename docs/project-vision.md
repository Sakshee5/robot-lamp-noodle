# Why I’m building a lamp robot

I got the chance to lead a human-robot interaction (HRI) project at work. The project was deprioritized but I am still drawn to answering the questions that enable seamless HRI. What makes a robot decide to act? When should it ask me what I meant? How can it show me what it noticed, why it responded, and how it’s going to help? I want to be able to follow what a robot is doing in the moment, through the way it talks, moves, or directs my attention.

I’m building Noodle (a lamp with a loosey-goosey neck practically names itself) to explore those questions and see how far the same interaction system can scale. I want to be able to add behaviors one at a time and carry them over to other robots. Each behavior should run on its own and declare what it needs from the hardware. A robot with a camera can detect that someone has arrived. That same event could prompt Noodle to turn and blink or a robot with an arm to wave. A robot profile connects each behavior to the hardware that can carry it out. [How behaviors work](behavior-model.md)

## Why a lamp?

- **It already has utility and a space at home.** A lamp provides directed light and fits naturally in a home.
- **The neck and light can express a lot.** The same motion that aims the beam can nod, perk up, or droop. Pairing movement with blinks, pulses, or changes in brightness gives a lamp character.
- **A fixed base makes for a manageable first robot.** The neck has enough movement to explore aiming, gesture, and character. A second arm, adjustable height, or wheels can extend what the lamp can do later.
- **The computer that runs Noodle can sit on the desk.** For a physical robot, a laptop or Jetson Orin can be placed on the same desk for processing.
- **It’s easy to prototype in simulation.** Open-source lamp designs provide a starting point for the body. The browser simulator can use a laptop’s webcam, microphone, and speakers to try out interactions before the hardware is built.

## How HRI makes directed light more useful

- **Aiming with speech or gestures.** Someone can point to a spot or say “light the page on the left,” then adjust the aim with “a little lower.” The beam shows which spot the lamp picked.
- **Drawing attention to a task.** Putting down an open notebook could bring up a familiar light setting. The lamp could learn which side to light the page from so the person’s writing hand casts less shadow on it.
- **Revealing details by changing the angle.** A low beam across a surface makes scratches, grain, and raised edges easier to see. Backlighting can reveal details in translucent material. A request to make a detail easier to see could change the angle as well as the brightness.
- **Lighting a face or changing the mood.** For a call or a photo, Noodle could aim soft, warm light toward the person’s face. To set the mood, it could bounce dimmer light off the wall. After sunset, it could turn on when someone sits down in a dark room and adjust its brightness to the ambient light.

## How Noodle could keep people company

Someone sits down on the couch and asks Noodle to put on a song. As the music starts, the lamp bobs its head and pulses its light to the beat. With a camera, microphone, and speaker, the same lamp that lights the desk could take part in what’s happening around the room too.

- **Idle motion.** Noodle could occasionally look around or shift its posture between interactions, giving the lamp a little life during quiet stretches.
- **Greeting someone who comes in.** Noodle might turn toward the door, give a little nod, or say hello. A quick glance can acknowledge someone passing through, while a spoken greeting can open a conversation when they stop to talk.
- **Starting a conversation about what it sees.** If someone walks in with a drink, Noodle might ask what they’re having. If it spots a new object on the table, it could ask “What’s that?” It might also ask what someone is making when it sees them tinkering. Part of the design is figuring out when a question feels welcome.
- **Remembering people.** Noodle could remember names, preferences, and past conversations. If someone mentions learning a song, it might ask how practice went the next time they chat.
- **Remembering the room.** Noodle could learn what usually sits on the desk and recognize when something changes. It might recognize a model someone brings out to work on again or say where it last saw a pair of headphones.
- **Helping from across the room.** Like Alexa or Siri, Noodle could play a Spotify playlist, check someone’s calendar, set a reminder, or read the news aloud. It could turn toward the person making the request and nod when it’s done.
- **Taking a privacy nap.** When someone asks Noodle to nap, its sensors shut down and its resting posture makes that state visible. The light can still be used manually.

## How the lamp can grow

### A second neck

One neck could keep the work lit while the other positions an attachment. Different heads would give the second neck different jobs.

- **Gripper.** Hold a workpiece steady under the light, pass someone a tool, or put familiar objects back in place when the desk is idle.
- **Magnifying glass.** Position the lens over a small part and aim the lamp at the same spot so someone can inspect or repair it with both hands free.
- **Projector.** Put instructions or a reference image on the wall while the lamp illuminates the work. A projected grid or a line laser aimed at the desk could help line up parts or mark a cut line.
- **Phone mount or charging dock.** Hold a phone above the desk for a hands-free recording or turn it toward someone for a video call while the main neck lights the shot.
- **Mini fan.** Aim a breeze toward someone’s seat and keep the light on the desk.

### Wheels and an adjustable neck

Wheels could bring the light to wherever someone is working. Noodle could move to the other side of a workbench to get around a shadow or roll to a dark shelf to help find something. An adjustable neck could raise the beam above a countertop or lower it to look under furniture. With a battery, a mobile Noodle could also light the floor ahead of someone during a power outage.
