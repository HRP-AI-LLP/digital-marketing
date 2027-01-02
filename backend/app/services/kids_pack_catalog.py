"""What a kids character's action pack (version 2) holds: 15 categories of 15 clips each, every clip filmed from its own
angle, all on a plain background that is cut out afterwards (transparent PNG / WebM) so the clips fit any scene.

Stages are the still pictures the clips start from (drawn from the reference picture with Qwen-Image-Edit): one per
camera angle. Clip = (category, action, stage, camera). "True to the animal" actions are written per character by the
AI; everything else is here. The wording works for any animal, toy or creature ("with its trunk, wing, paw or hand, as
its body allows").
"""
from __future__ import annotations

PACK_VERSION = 2

PLAIN = ("on a plain pure white studio background, evenly lit, no floor line, no shadow, no scenery, nothing else in "
         "the picture")

# key, label, what the picture shows
STAGES: list[tuple[str, str, str]] = [
    ("front", "Front", f"the same character, full body, standing, facing the viewer, the whole body visible, {PLAIN}"),
    ("face", "Close-up", f"a close-up portrait of the same character: only the head and shoulders, the face fills most "
                         f"of the picture, facing the viewer, a friendly smile with the mouth slightly open, {PLAIN}"),
    ("face34", "Close-up, three-quarter", f"a close-up portrait of the same character turned three-quarters to the "
                                           f"left: head and shoulders only, the face fills the picture, smiling, {PLAIN}"),
    ("q_left", "Three-quarter left", f"the same character, full body, turned three-quarters to the left, {PLAIN}"),
    ("q_right", "Three-quarter right", f"the same character, full body, turned three-quarters to the right, {PLAIN}"),
    ("side_left", "Side, facing left", f"the same character seen exactly from the side, facing left, full body, {PLAIN}"),
    ("side_right", "Side, facing right", f"the same character seen exactly from the side, facing right, full body, "
                                         f"in mid-step as if walking, {PLAIN}"),
    ("back", "Back", f"the same character seen from behind, full body, {PLAIN}"),
    ("high", "From above", f"the same character seen from above (high camera looking down), full body, looking up at "
                           f"the viewer, {PLAIN}"),
    ("low", "From below", f"the same character seen from below (low camera looking up), full body, heroic and cute, "
                          f"{PLAIN}"),
]
STAGE_KEYS = [k for k, _l, _p in STAGES]

# the angle each clip of a category is filmed from, in order (15): front, both three-quarters, both sides, high, low...
ANGLES = ["front", "q_left", "q_right", "side_right", "front", "low", "high", "q_left", "side_left", "q_right",
          "front", "back", "q_right", "q_left", "front"]
FACE_ANGLES = ["face", "face34", "face", "face34", "face", "front", "face34", "face", "face34", "face", "q_left",
               "face", "face34", "face", "q_right"]

# camera moves mixed in, so a category isn't 15 locked-off shots
CAMERAS = ["the camera stays still", "the camera slowly moves closer", "the camera stays still",
           "the camera slowly follows alongside", "the camera stays still", "the camera slowly moves back",
           "the camera stays still", "the camera gently circles a little to the side", "the camera stays still",
           "the camera slowly moves closer", "the camera stays still", "the camera slowly rises", "the camera stays still",
           "the camera gently circles a little to the side", "the camera stays still"]

BODY = "with its trunk, wing, paw or hand, as its body allows"

# category: (label, uses close-up angles, [(key, label, action)]) — 15 actions each
CATEGORIES: list[tuple[str, str, bool, list[tuple[str, str, str]]]] = [
    ("basics", "Basics", False, [
        ("idle", "Idle", "stands in place, breathing gently, blinking, looking around curiously"),
        ("walk", "Walk", "walks forward with clear steps, legs moving one after another the way its real animal walks"),
        ("run", "Run", "runs playfully, legs pumping, bouncing, full of energy, the way its real animal runs"),
        ("jump", "Jump", "jumps up happily with both feet and lands softly"),
        ("hop", "Hop", "hops along cheerfully, one bouncy hop after another"),
        ("turn", "Turn around", "turns all the way around on the spot and faces the viewer again"),
        ("sit", "Sit down", "sits down on the ground comfortably"),
        ("stand_up", "Stand up", "stands up from sitting and stretches a little"),
        ("lie_down", "Lie down", "lies down on its tummy and rests its head"),
        ("tiptoe", "Tiptoe", "tiptoes quietly and carefully, like sneaking up for a surprise"),
        ("march", "March", "marches proudly, lifting its knees high, swinging its arms"),
        ("skip", "Skip", "skips along happily"),
        ("spin", "Spin", "spins round and round playfully, then stops a little dizzy and smiles"),
        ("stretch", "Stretch", "stretches its whole body up high after waking"),
        ("bow", "Bow", "bows politely to the viewer"),
    ]),
    ("feelings", "Feelings", True, [
        ("happy", "Happy", "is very happy, with a big joyful smile, bouncing a little"),
        ("sad", "Sad", "is a little sad, looks down, then looks up hopefully"),
        ("surprised", "Surprised", "is surprised: eyes wide, mouth makes an O, then smiles"),
        ("laugh", "Laughing", "laughs heartily, eyes squeezed shut with joy, shaking with giggles"),
        ("sleepy", "Sleepy", "is sleepy: yawns big, eyelids slowly close, head nods"),
        ("grumpy", "A bit grumpy", "is a little grumpy, pouts and crosses its arms, then smiles again"),
        ("nervous", "A bit nervous", "is a little nervous, fidgets shyly, then takes a brave breath"),
        ("shy", "Shy", "is shy, hides its face a little, then peeks out smiling"),
        ("proud", "Proud", "is proud, puffs out its chest and smiles"),
        ("excited", "Excited", "is super excited, wiggles and claps with joy"),
        ("confused", "Confused", "is confused, tilts its head and scratches it"),
        ("bored", "Bored", "is bored, sighs and rests its chin, then perks up"),
        ("curious", "Curious", "is curious, leans in to look closely at something, eyes wide"),
        ("loving", "Loving", "feels love, hugs itself warmly and smiles softly"),
        ("thinking", "Thinking", "is thinking hard, looks up, then has an idea and smiles"),
    ]),
    ("true_animal", "True to the animal", False, []),  # written per character by the AI (15)
    ("daily", "Daily life", False, [
        ("eat", "Eating", "eats its favourite food happily, the food clearly visible"),
        ("drink", "Drinking", "drinks water happily"),
        ("bath", "Bath time", "splashes happily in a bath with bubbles"),
        ("brush", "Brushing teeth", "brushes its teeth with a toothbrush"),
        ("sleep", "Sleeping", "sleeps peacefully, breathing slowly"),
        ("wake", "Waking up", "wakes up, rubs its eyes and stretches"),
        ("yawn", "Yawning", "gives a big sleepy yawn"),
        ("dress", "Getting dressed", "puts on a little cap and looks pleased"),
        ("comb", "Combing hair", "combs its hair neatly"),
        ("breakfast", "Breakfast", "eats breakfast from a bowl with a spoon"),
        ("school_bag", "School bag", "puts on a small school bag, ready to go"),
        ("wave_bye", "Going out", "waves goodbye and walks out happily"),
        ("home", "Coming home", "comes home and sighs happily"),
        ("story", "Bedtime story", "listens to a bedtime story, eyes slowly closing"),
        ("tidy_bed", "Making the bed", "tidies its bed neatly"),
    ]),
    ("play", "Play", False, [
        ("ball", "Playing ball", "plays with a colourful ball, tossing and catching it"),
        ("kick", "Kicking a ball", "kicks a ball gently and cheers"),
        ("hide", "Hide and seek", "covers its eyes counting, then looks around"),
        ("peekaboo", "Peekaboo", "plays peekaboo, hiding its face and popping out smiling"),
        ("swing", "On a swing", "swings happily on a swing"),
        ("slide", "Slide", "slides down a little slide and laughs"),
        ("blocks", "Building blocks", "stacks colourful blocks into a tower"),
        ("bubbles", "Blowing bubbles", "blows soap bubbles and watches them float"),
        ("kite", "Flying a kite", "flies a kite, holding the string"),
        ("balloon", "Balloon", "holds a red balloon and bounces it"),
        ("puddle", "Puddle jump", "jumps into a puddle with a splash"),
        ("drum", "Toy drum", "plays a little toy drum"),
        ("car", "Toy car", "pushes a toy car along"),
        ("draw", "Drawing", "draws with crayons, smiling"),
        ("sandcastle", "Sandcastle", "builds a little sandcastle"),
    ]),
    ("learning", "Learning", False, [
        ("count", "Counting", f"counts on its fingers one, two, three ({BODY})"),
        ("point", "Pointing", f"points at something to the side and explains ({BODY})"),
        ("read", "Reading", "reads a picture book with interest"),
        ("write", "Writing", "writes on a small slate with chalk"),
        ("hand_up", "Hand up", f"raises its hand to answer a question ({BODY})"),
        ("think_answer", "Thinking of an answer", "thinks, then smiles with the answer"),
        ("abc", "ABC", "holds up a card with a big letter A"),
        ("numbers", "Numbers", "holds up a card with a big number 1"),
        ("colours", "Colours", "holds up a red ball and a blue ball"),
        ("shapes", "Shapes", "holds up a circle and a square"),
        ("clap_rhythm", "Clapping a rhythm", "claps a simple rhythm"),
        ("listen", "Listening", "listens carefully, hand to its ear"),
        ("nod_learn", "Understanding", "nods, understanding, and smiles"),
        ("teach", "Teaching", "explains something to the viewer with friendly gestures"),
        ("star", "Well done", "gets a gold star and jumps with joy"),
    ]),
    ("greetings", "Greetings", False, [
        ("wave", "Wave", f"waves hello to the viewer ({BODY}), smiling"),
        ("namaste", "Namaste", "folds its hands in namaste and smiles"),
        ("bow_greet", "Bow", "bows politely"),
        ("hug", "Hug", "opens its arms and gives a big warm hug"),
        ("high_five", "High five", "gives a cheerful high five"),
        ("goodbye", "Goodbye", "waves goodbye warmly"),
        ("good_morning", "Good morning", "stretches and waves good morning"),
        ("good_night", "Good night", "waves good night sleepily"),
        ("welcome", "Welcome", "opens its arms wide in welcome"),
        ("thank", "Thank you", "puts its hand on its heart and nods thank you"),
        ("come_here", "Come here", "waves the viewer to come closer"),
        ("blow_kiss", "Blowing a kiss", "blows a kiss"),
        ("salute", "Salute", "gives a cheerful salute"),
        ("handshake", "Handshake", "offers its hand for a handshake"),
        ("celebrate", "Hooray", "throws its arms up and cheers hooray"),
    ]),
    ("reactions", "Reactions", True, [
        ("clap", "Clap", "claps happily"),
        ("thumbs_up", "Thumbs up", f"gives a thumbs up ({BODY})"),
        ("yes", "Yes", "nods yes happily"),
        ("no", "No", "shakes its head no, smiling"),
        ("shrug", "I don't know", "shrugs with a smile"),
        ("oops", "Oops", "says oops, covering its mouth and giggling"),
        ("wow", "Wow", "looks amazed: wow!"),
        ("yay", "Yay", "cheers yay with both arms up"),
        ("hmm", "Hmm", "goes hmm, tapping its chin"),
        ("ok", "Okay", f"makes an okay sign and winks ({BODY})"),
        ("giggle", "Giggle", "giggles softly"),
        ("wink", "Wink", "winks at the viewer"),
        ("gasp", "Gasp", "gasps in surprise, then smiles"),
        ("applaud", "Applause", "applauds enthusiastically"),
        ("facepalm", "Silly me", "gently taps its forehead: silly me, and laughs"),
    ]),
    ("dance", "Dance & songs", False, [
        ("dance", "Dance", "dances happily to music, swaying and bouncing to the beat"),
        ("twirl", "Twirl", "twirls gracefully"),
        ("sway", "Sway", "sways side to side to a gentle song"),
        ("conga", "Step dance", "does a simple step dance, left and right"),
        ("arms_up", "Arms up", "dances with its arms waving up high"),
        ("head_bob", "Head bob", "bobs its head to the music"),
        ("sing_pose", "Singing pose", "sings with joy, arms open"),
        ("clap_dance", "Clap and dance", "claps and dances"),
        ("bhangra", "Bhangra", "does a happy bhangra dance"),
        ("garba", "Garba", "does a garba spin with little claps"),
        ("lullaby", "Lullaby", "sways slowly to a lullaby, eyes half closed"),
        ("jump_dance", "Jump dance", "jumps and dances to a fast beat"),
        ("robot", "Robot dance", "does a funny robot dance"),
        ("freeze", "Freeze dance", "dances, then freezes in a funny pose"),
        ("finale", "Big finish", "finishes a dance with a big happy pose"),
    ]),
    ("exercise", "Exercise & sports", False, [
        ("yoga", "Yoga", "does a simple yoga tree pose, balancing"),
        ("jumping_jacks", "Jumping jacks", "does jumping jacks"),
        ("toe_touch", "Touch toes", "bends to touch its toes"),
        ("arm_circles", "Arm circles", "makes big arm circles"),
        ("squat", "Squats", "does little squats"),
        ("kick_ball", "Football", "kicks a football"),
        ("bat", "Cricket", "swings a small cricket bat"),
        ("basket", "Basketball", "throws a ball into a hoop"),
        ("race", "Race", "runs a race and wins, arms up"),
        ("skipping", "Skipping rope", "jumps with a skipping rope"),
        ("swim", "Swimming", "swims happily"),
        ("cycle", "Cycling", "rides a small bicycle"),
        ("stretch_sport", "Warm-up stretch", "does a warm-up stretch"),
        ("balance", "Balancing", "balances on one foot, wobbling and laughing"),
        ("trophy", "Trophy", "holds up a little trophy proudly"),
    ]),
    ("weather", "Weather & seasons", False, [
        ("cold", "Cold", "shivers in the cold, wrapped in a scarf"),
        ("hot", "Hot", "fans itself on a hot sunny day"),
        ("rain", "Rain", "holds a small umbrella in the rain"),
        ("snow", "Snow", "catches snowflakes happily"),
        ("wind", "Windy", "holds its cap on in the wind"),
        ("sunny", "Sunny day", "enjoys the sunshine, eyes closed, smiling"),
        ("rainbow", "Rainbow", "points up at a rainbow in wonder"),
        ("leaves", "Autumn leaves", "plays in falling leaves"),
        ("flowers", "Spring flowers", "smells a flower and smiles"),
        ("thunder", "Thunder", "covers its ears at thunder, then smiles bravely"),
        ("cloud", "Cloudy", "looks up at the clouds curiously"),
        ("ice_cream", "Summer treat", "licks an ice cream on a hot day"),
        ("raincoat", "Raincoat", "wears a yellow raincoat and splashes"),
        ("sunglasses", "Sunglasses", "puts on sunglasses and smiles"),
        ("warm", "Warming up", "warms its hands by rubbing them"),
    ]),
    ("festivals", "Festivals", False, [
        ("diya", "Diwali diya", "holds a glowing diya lamp carefully"),
        ("holi", "Holi colours", "throws soft coloured powder and laughs (Holi)"),
        ("kite_fest", "Kite festival", "flies a colourful kite (Makar Sankranti)"),
        ("rakhi", "Rakhi", "shows a colourful rakhi on its wrist"),
        ("eid", "Eid greeting", "greets warmly with a smile (Eid)"),
        ("christmas", "Christmas", "wears a little red cap and waves (Christmas)"),
        ("birthday", "Birthday", "blows out candles on a birthday cake"),
        ("gift", "Gift", "opens a gift box happily"),
        ("sweets", "Sweets", "shares a sweet laddoo"),
        ("rangoli", "Rangoli", "makes a colourful rangoli"),
        ("dandiya", "Dandiya", "plays dandiya with two sticks"),
        ("new_year", "New year", "cheers happy new year with confetti"),
        ("lantern", "Lantern", "holds a glowing paper lantern"),
        ("flag", "Flag", "waves a small flag proudly"),
        ("party", "Party", "wears a party hat and blows a party horn"),
    ]),
    ("habits", "Good habits", False, [
        ("wash_hands", "Washing hands", "washes its hands with soap"),
        ("share", "Sharing", "shares a toy with a friend off to the side"),
        ("sorry", "Saying sorry", "says sorry, hand on heart"),
        ("thank_you", "Saying thank you", "says thank you with a smile"),
        ("tidy", "Tidying up", "puts toys away in a box"),
        ("water_plants", "Watering plants", "waters a small plant"),
        ("recycle", "Recycling", "puts a bottle into a recycling bin"),
        ("queue", "Waiting turn", "waits patiently for its turn"),
        ("help", "Helping", "helps by carrying a small box"),
        ("kind", "Being kind", "pats a friend kindly"),
        ("listen_parents", "Listening", "listens carefully and nods"),
        ("cross_road", "Road safety", "looks left and right before crossing"),
        ("healthy_food", "Healthy food", "eats an apple happily"),
        ("drink_water", "Drinking water", "drinks a glass of water"),
        ("sleep_early", "Sleeping on time", "yawns and goes to bed early"),
    ]),
    ("camera", "360° & camera", False, [
        ("orbit", "360° turn", "stands still and smiles while the camera circles all the way around it, 360 degrees"),
        ("orbit_wave", "360° wave", "waves while the camera circles all the way around it"),
        ("zoom_in", "Zoom in", "smiles while the camera slowly zooms in to its face"),
        ("zoom_out", "Zoom out", "waves while the camera slowly pulls back"),
        ("tilt_up", "Tilt up", "stands while the camera tilts up from its feet to its smiling face"),
        ("crane", "Rise up", "looks up while the camera rises above it"),
        ("top_spin", "From the top", "looks up and waves while the camera turns slowly above it"),
        ("dolly_left", "Slide left", "poses while the camera slides slowly to the left"),
        ("dolly_right", "Slide right", "poses while the camera slides slowly to the right"),
        ("low_hero", "Hero shot", "strikes a proud pose, seen from a low angle"),
        ("close_eyes", "Eyes close-up", "blinks cutely in an extreme close-up"),
        ("pose_1", "Pose", "strikes a cute pose for a photo"),
        ("pose_2", "Peace sign", f"makes a peace sign and smiles ({BODY})"),
        ("spin_cam", "Spin with camera", "spins while the camera circles the other way"),
        ("intro", "Hello intro", "jumps into view and waves hello"),
    ]),
]

TALK_LINES: list[tuple[str, str]] = [  # short (one clip each, no join), in the character's own voice
    ("en", "Hello friends! I'm {name}!"),
    ("en", "Let's play together today!"),
    ("en", "Can you count with me? One, two, three!"),
    ("en", "Wow, that's so much fun!"),
    ("en", "Thank you, my friend!"),
    ("en", "Let's learn something new!"),
    ("en", "Good night, sweet dreams!"),
    ("en", "Yay! We did it!"),
    ("hi", "नमस्ते दोस्तों! मैं {name} हूँ!"),
    ("hi", "चलो आज साथ में खेलें!"),
    ("hi", "मेरे साथ गिनो, एक, दो, तीन!"),
    ("hi", "वाह! कितना मज़ा आया!"),
    ("hi", "धन्यवाद, मेरे दोस्त!"),
    ("hi", "चलो कुछ नया सीखें!"),
    ("hi", "शुभ रात्रि, मीठे सपने!"),
]
SING_LINES = ["La la la, the sun is bright!", "Twinkle, twinkle, little star, la la la!"]


def all_actions() -> list[tuple[str, str, bool, list[tuple[str, str, str]]]]:
    return CATEGORIES


def total_items(animal_actions: int = 15) -> int:
    return len(STAGES) + 1 + sum(len(a) for _k, _l, _f, a in CATEGORIES) + animal_actions + len(TALK_LINES)
