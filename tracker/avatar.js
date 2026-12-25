"use strict";
// Draws the cartoon avatars: the one each person designs, and the one every agent has.
//
// A person's avatar is called a look. It is a small object of choices and colours, such as
// { hair: "bob", skin: "#f1c7a5" }, and that is all that needs keeping: the picture is drawn from
// it each time, at any size.
//   Avatar.draw(look, { name, crop })  the picture. Crop to the "head" or the "body" if it is small
//   Avatar.bot(name)                   the picture of an agent
//   Avatar.initial(text)               a letter in a circle, for someone without an avatar
//   Avatar.clean(look)                 the same look, with anything missing or unknown set to its default
//   Avatar.random()                    a surprise
//   Avatar.CHOICES, Avatar.COLOURS     what there is to choose from
//
// Pictures are 100 by 100. Heads and hair are drawn on their own 100 by 100 grid, which HEAD
// shrinks to leave room for the clothes.
const Avatar = (() => {
const LINE = "#2a2430", HEAD = "translate(14 2) scale(.72)";

// Every choice, in the order the customiser offers them: [id, label]. The first is the default,
// apart from those in USUAL
const CHOICES = {
  gender: [["woman", "Woman"], ["man", "Man"]],
  age: [["young", "Young"], ["adult", "Adult"], ["middle", "Middle aged"], ["old", "Old"], ["ancient", "Ancient"]],
  face: [["oval", "Oval"], ["round", "Round"], ["square", "Square"], ["heart", "Heart"], ["long", "Long"], ["strong", "Strong jaw"], ["soft", "Soft"]],
  nose: [["button", "Button"], ["round", "Round"], ["long", "Long"], ["wide", "Wide"], ["pointed", "Pointed"], ["curved", "Curved"]],
  brows: [["natural", "Natural"], ["thin", "Thin"], ["arched", "Arched"], ["straight", "Straight"], ["thick", "Thick"], ["bushy", "Bushy"]],
  ears: [["normal", "Normal"], ["small", "Small"], ["large", "Large"], ["pointed", "Pointed"]],
  hair: [["short", "Short"], ["none", "Bald"], ["buzz", "Buzz cut"], ["fade", "Fade"], ["crop", "Cropped fringe"], ["side", "Side parting"], ["slick", "Slicked back"], ["quiff", "Quiff"], ["pompadour", "Pompadour"], ["spiky", "Spiky"], ["messy", "Messy"], ["curtains", "Curtains"], ["flat", "Flat top"], ["mohawk", "Mohawk"], ["curlytop", "Curly top"], ["curly", "Curly"], ["afro", "Afro"], ["receding", "Receding"], ["sides", "Bald on top"], ["topknot", "Top knot"], ["cornrows", "Cornrows"], ["locs", "Locs"], ["pixie", "Pixie cut"], ["bob", "Bob"], ["bobfringe", "Bob, fringe"], ["wavybob", "Wavy bob"], ["long", "Long"], ["longfringe", "Long, fringe"], ["swept", "Side swept"], ["wavy", "Long waves"], ["curls", "Long curls"], ["halfup", "Half up"], ["ponytail", "Ponytail"], ["highpony", "High ponytail"], ["bunches", "Bunches"], ["plaits", "Two plaits"], ["plait", "Side plait"], ["bun", "Bun"], ["buns", "Space buns"]],
  beard: [["none", "None"], ["light", "Light stubble"], ["stubble", "Stubble"], ["moustache", "Moustache"], ["pencil", "Pencil"], ["handlebar", "Handlebar"], ["walrus", "Walrus"], ["horseshoe", "Horseshoe"], ["soul", "Soul patch"], ["goatee", "Goatee"], ["vandyke", "Van Dyke"], ["circle", "Circle beard"], ["strap", "Chin strap"], ["chops", "Mutton chops"], ["short", "Short beard"], ["full", "Full beard"], ["pointed", "Pointed beard"], ["long", "Long beard"], ["forked", "Forked beard"], ["plaited", "Plaited beard"], ["wizard", "Wizard"]],
  top: [["vneck", "T-shirt, V neck"], ["uneck", "T-shirt, U neck"], ["shirt", "Shirt"], ["jumper", "Jumper"], ["hoodie", "Hoodie"], ["top1", "Top 1"], ["top2", "Top 2"], ["top3", "Top 3"], ["top4", "Top 4"], ["top5", "Top 5"], ["top6", "Top 6"]],
  pattern: [["plain", "Plain"], ["stripes", "Stripes"], ["pinstripes", "Pinstripes"], ["diagonal", "Diagonal"], ["gingham", "Gingham"], ["tartan", "Tartan"], ["dots", "Dots"], ["stars", "Stars"], ["hearts", "Hearts"], ["flowers", "Flowers"], ["zigzag", "Zigzag"], ["diamonds", "Diamonds"], ["waves", "Waves"], ["camo", "Camouflage"]],
  glasses: [["none", "None"], ["round", "Round"], ["oval", "Oval"], ["square", "Square"], ["rectangle", "Rectangle"], ["hexagon", "Hexagon"], ["cateye", "Cat eye"], ["aviator", "Aviator"], ["halfmoon", "Half moon"], ["sun", "Sunglasses"]],
};
const USUAL = { age: "adult" };
// Colours can be anything. These are where they start
const COLOURS = { skin: "#f1c7a5", hairColour: "#6b4226", topColour: "#1f9384", patternColour: "#ffffff", background: "#c9eadf" };
const LIKELY_SKIN = ["#ffe3d3", "#f8cfae", "#f1c7a5", "#e2ab7c", "#c78f5c", "#9a623d", "#70462d"];
const LIKELY_HAIR = ["#2f2a2e", "#3d2a20", "#6b4226", "#8a5a33", "#c99b52", "#edc866", "#d0662a", "#a5432a"];
const LIKELY_GREY = ["#8f929b", "#b9bcc4", "#d3d5da", "#f0efec"];

function clean(look) {
  const tidy = {};
  for (const [part, options] of Object.entries(CHOICES)) {
    const wanted = look && look[part];
    tidy[part] = options.some(o => o[0] === wanted) ? wanted : USUAL[part] || options[0][0];
  }
  for (const [part, usual] of Object.entries(COLOURS)) {
    const wanted = look && look[part];
    tidy[part] = typeof wanted === "string" && /^#[0-9a-f]{6}$/i.test(wanted) ? wanted.toLowerCase() : usual;
  }
  return tidy;
}
function pick(list) { return list[Math.floor(Math.random() * list.length)]; }
// Any hue, as strong and as light as asked for
function anyColour(strength, light) {
  const hue = Math.random() * 12, spread = strength * Math.min(light, 1 - light);
  const part = turn => { const k = (turn + hue) % 12; return light - spread * Math.max(-1, Math.min(k - 3, 9 - k, 1)); };
  return "#" + [0, 8, 4].map(turn => Math.round(part(turn) * 255).toString(16).padStart(2, "0")).join("");
}
function random() {
  const look = {};
  for (const [part, options] of Object.entries(CHOICES)) look[part] = pick(options)[0];
  // Extras on everyone would make the surprises look alike
  look.age = pick(["young", "young", "adult", "adult", "adult", "middle", "middle", "old", "ancient"]);
  if (look.gender === "woman" || look.age === "young" || Math.random() < .5) look.beard = "none";
  if (look.gender === "man" && look.top.startsWith("top")) look.top = pick(["vneck", "uneck", "shirt", "jumper", "hoodie"]);
  if (Math.random() < .8 && look.ears === "pointed") look.ears = "normal";
  if (Math.random() < .6) look.glasses = "none";
  if (Math.random() < .4) look.pattern = "plain";
  const hairs = { middle: [...LIKELY_HAIR, ...LIKELY_GREY], old: LIKELY_GREY, ancient: LIKELY_GREY }[look.age] || LIKELY_HAIR;
  return Object.assign(look, { skin: pick(LIKELY_SKIN), hairColour: pick(hairs), topColour: anyColour(.55, .5), patternColour: anyColour(.7, .85), background: anyColour(.6, .85) });
}

/* ---------- drawing ---------- */
// Every string below is written here, apart from colours, which clean() has checked. So it is all
// safe to use as markup
function shape(d, fill, width) { return `<path d="${d}" fill="${fill || "none"}" stroke="${LINE}" stroke-width="${width || 2.4}"/>`; }
function fillOnly(d, fill, opacity) { return `<path d="${d}" fill="${fill}"${opacity ? ` fill-opacity="${opacity}"` : ""}/>`; }
function faint(d, width) { return `<path d="${d}" fill="none" stroke="${LINE}" stroke-opacity=".45" stroke-width="${width || 1.5}"/>`; }
function dot(x, y, r, fill, width) { return `<circle cx="${x}" cy="${y}" r="${r}" fill="${fill}"${width === 0 ? "" : ` stroke="${LINE}" stroke-width="${width || 2.4}"`}/>`; }
// The same thing on the other side
function mirrored(markup) { return markup + `<g transform="matrix(-1 0 0 1 100 0)">${markup}</g>`; }
// Overlapping circles with one outline around them all
function cluster(circles, fill) {
  return circles.map(([x, y, r]) => dot(x, y, r, fill, 4.8)).join("") + circles.map(([x, y, r]) => dot(x, y, r, fill, 0)).join("");
}
// A line thick enough to have an outline of its own
function strand(d, fill, width) {
  return `<path d="${d}" fill="none" stroke="${LINE}" stroke-width="${width + 4.4}"/><path d="${d}" fill="none" stroke="${fill}" stroke-width="${width}"/>`;
}
// Mix a colour with black, or with white if the amount is above 0
function shade(colour, amount) {
  const towards = amount > 0 ? 255 : 0, share = Math.abs(amount);
  return "#" + [1, 3, 5].map(i => { const v = parseInt(colour.slice(i, i + 2), 16); return Math.round(v + (towards - v) * share).toString(16).padStart(2, "0"); }).join("");
}

/* ---------- the face ---------- */
// Half the width of the cheeks, of the jaw and how low it is, then of the chin and how low it is
const FACES = {
  oval: [23, 18.8, 61, 11, 75], round: [24.5, 21.5, 60, 13, 73], square: [23, 22, 63, 17, 74.5], heart: [24, 15.5, 61, 5, 76],
  long: [21.8, 18, 65, 9, 80], strong: [23, 21.5, 64, 9, 78], soft: [23.5, 19.5, 59, 11, 72.5],
};
// Along the jaw from one side to the other, starting `from` that far down and `out` that far outside the face
function jawline([cheek, jaw, low, chin, bottom], from, out) {
  const c = cheek + out * .4, j = jaw + out, b = bottom + out, bend = (j - chin) * .45, drop = (b - low) * .62, ease = 5 * bend / drop;
  return `M${50 - c} ${from} C${50 - c} ${from + (low - from) * .55} ${50 - j - ease} ${low - 5} ${50 - j} ${low} C${50 - j + bend} ${low + drop} ${50 - chin} ${b} 50 ${b}`
    + ` C${50 + chin} ${b} ${50 + j - bend} ${low + drop} ${50 + j} ${low} C${50 + j + ease} ${low - 5} ${50 + c} ${from + (low - from) * .55} ${50 + c} ${from}`;
}
function headShape(face) { return `${jawline(face, 43, 0)} C${50 + face[0]} 26 64 16 50 16 C36 16 ${50 - face[0]} 26 ${50 - face[0]} 43 Z`; }

function eye(x, r) { return dot(x, 47, r, LINE, 0) + dot(x + r / 3, 47 - r / 3, r / 3, "#fff", 0); }
const LASHES = mirrored(shape("M36.9 45.6 L33.6 44.2 M37.7 44.2 L35.2 41.7", null, 1.7));
const SMILE = shape("M42.5 61 C45 65.5 55 65.5 57.5 61");
const NOSES = {
  button: shape("M47.7 53.4 C48.5 55.7 51.7 55.7 52.4 53.4", null, 2),
  round: shape("M46.6 51.4 C44.4 54.6 47.2 56.9 50 56.2 C52.8 56.9 55.6 54.6 53.4 51.4", null, 2),
  long: shape("M49.2 43.5 C49 48.5 45.6 53 46.9 55.2 C48 56.8 51.6 56.6 52.9 55.2", null, 2),
  wide: shape("M45 52.4 C43 55.8 46.2 57.4 48.2 55.8 C49.2 57 50.8 57 51.8 55.8 C53.8 57.4 57 55.8 55 52.4", null, 2),
  pointed: shape("M51 44.5 L46 54.6 C47.4 55.8 49.5 55.8 51 55.2", null, 2),
  curved: shape("M49.4 42.5 C54 46 55.6 50.6 54.2 54.4 C52.4 56.4 49.6 56 48.4 54.8", null, 2),
};
const BROW = "M35.3 38.6 C37.3 36.2 42 36.2 44.6 38";
function brow(d, colour, width) { return mirrored(`<path d="${d}" fill="none" stroke="${colour}" stroke-width="${width}"/>`); }
const BROWS = {
  natural: (c, man) => brow(BROW, c, man ? 3 : 2.4),
  thin: c => brow("M35 38.8 C37.3 36 42 36 44.8 37.6", c, 1.4),
  arched: c => brow("M34.6 39.6 L39 35.2 L44.8 37.4", c, 2.4),
  straight: c => brow("M35 37.8 H44.8", c, 2.8),
  thick: c => brow(BROW, c, 4.4),
  bushy: c => brow("M35.6 38.6 C37.6 36.8 41.6 36.8 44.2 38", c, 4.2) + brow("M34.8 37.6 L33.8 36.6 M37 36.2 L36.4 34.8 M39.6 35.6 L39.6 34.2 M42.4 36 L43.2 34.8 M44.6 37.4 L45.8 36.8", c, 1.8),
};
const EARS = {
  normal: (x, skin) => dot(x, 48, 5, skin),
  small: (x, skin) => dot(x + .8, 48, 3.6, skin),
  large: (x, skin) => dot(x - 1, 47, 7, skin) + faint(`M${x - 3.6} 45.4 C${x - 2.6} 43.4 ${x} 43.4 ${x} 46`),
  pointed: (x, skin) => shape(`M${x + 2} 42 C${x - 3} 41 ${x - 8} 36 ${x - 10} 31 C${x - 11} 41 ${x - 7} 52 ${x + 2} 53 Z`, skin),
};
// Closer to the nose on a narrow face, so that it stays inside the outline
function blush([, jaw], opacity) { return mirrored(`<circle cx="${50 - Math.min(15, jaw - 3.8)}" cy="56" r="4.4" fill="#e8505b" fill-opacity="${opacity}"/>`); }
// The lines on a face build up with age
function lines(d, strength, width) { return `<path d="${d}" fill="none" stroke="${LINE}" stroke-opacity="${strength}" stroke-width="${width}"/>`; }
const CHEEK_LINE = "M44 55.6 C41.2 57 39.8 59.6 39.8 62.6", UNDER_EYE = "M36.6 52 C38.2 53.6 41.4 53.8 43.4 52.6", CROWS_FEET = "M32.8 49.6 L30 50.8 M33.6 52 L31.2 54";
const FOREHEAD = "M40 32 C43 31 46.5 30.8 50 30.8 C53.5 30.8 57 31 60 32", FOREHEAD_TOP = "M42 28.2 C47 27 53 27 58 28.2";
// How each age changes the shape of the face, the size of the eyes and the cheeks. Then what goes
// over the eyes
const AGES = {
  young: { face: [.4, -.6, -1.4, -1, -2.4], eyes: 4.1, skin: face => blush(face, .38) },
  adult: { face: [0, 0, 0, 0, 0], eyes: 3.3, skin: face => blush(face, .16) },
  middle: { face: [0, .4, .4, .6, 0], eyes: 3.2, skin: face => blush(face, .14) + mirrored(lines(`${CHEEK_LINE} ${UNDER_EYE}`, .4, 1.4)) + lines(FOREHEAD, .3, 1.3) },
  old: { face: [-.4, 1, 1.4, 1.4, .6], eyes: 3, skin: face => blush(face, .12) + mirrored(lines(`${CHEEK_LINE} ${UNDER_EYE}`, .6, 1.6) + lines(CROWS_FEET, .45, 1.4)) + lines(`${FOREHEAD} ${FOREHEAD_TOP}`, .45, 1.4),
    lids: () => mirrored(lines("M35.6 44.4 C37.6 42.4 42 42.4 44.2 44", .7, 1.6)) },
  ancient: { face: [-1.2, 1.4, 2.4, 2, 1.6], eyes: 2.9,
    skin: (face, colour) => blush(face, .1) + [[66.6, 41.4, 1.2], [65.4, 56, 1.5], [62.6, 26, 1.6]].map(([x, y, r]) => dot(x, y, r, shade(colour, -.24), 0)).join("")
      + mirrored(lines(`${CHEEK_LINE} ${UNDER_EYE} M41.2 65.4 C40.6 67 40.8 68.6 41.6 70`, .75, 1.8) + lines(`${CROWS_FEET} M36 59 C35.2 61 35.4 63 36.4 65`, .5, 1.5)) + lines(`${FOREHEAD} ${FOREHEAD_TOP} M44 24.4 C48 23.6 52 23.6 56 24.4`, .6, 1.5),
    lids: colour => mirrored(fillOnly("M35.4 46.6 C35.4 41.8 44.6 41.8 44.6 46.6 Z", colour) + shape("M35.2 47.2 C37.4 45.4 42 45.2 44.6 46", null, 1.8)) },
};

/* ---------- facial hair ---------- */
const UPPER_LIP = "M50 56.5 C46 53.5 38 54.5 35 59.5 C41 62 47 61.5 50 59 C53 61.5 59 62 65 59.5 C62 54.5 54 53.5 50 56.5 Z";
// From one cheek to the other, under the nose. It closes a jawline that starts at 47
function cheekline([cheek]) { return ` C${48 + cheek} 55 64 59 58 57.6 C54 56.6 46 56.6 42 57.6 C36 59 ${52 - cheek} 55 ${50 - cheek} 47 Z`; }
function wholeBeard(face, colour, skin, out, chin) {
  const longer = chin ? [face[0], face[1], face[2], face[3], face[4] + chin] : face;
  return shape(jawline(longer, 47, out) + cheekline(face), colour) + `<ellipse cx="50" cy="63.4" rx="10" ry="5" fill="${skin}"/>`;
}
const BEARDS = {
  none: () => "",
  light: (c, skin, face) => fillOnly(jawline(face, 50, -1) + cheekline(face), LINE, .16),
  stubble: (c, skin, face) => fillOnly(jawline(face, 50, -1) + cheekline(face), LINE, .34),
  moustache: c => shape(UPPER_LIP, c, 2),
  pencil: c => mirrored(`<path d="M49 58 C45.5 56.4 41.5 57 38.6 59.6" fill="none" stroke="${shade(c, -.3)}" stroke-width="2.2"/>`),
  handlebar: c => shape("M50 57 C46 54 40 55.5 36.5 58.6 C33.5 61 30.6 60 31 57 C28 59.5 29.5 65 34.5 64.4 C40 63.8 46 62 50 59.4 C54 62 60 63.8 65.5 64.4 C70.5 65 72 59.5 69 57 C69.4 60 66.5 61 63.5 58.6 C60 55.5 54 54 50 57 Z", c, 2),
  walrus: c => shape("M50 55.4 C44 52.6 35.5 55 33.6 64.6 C37 66.4 40 65.8 42 64 C44.5 66 47.5 65.6 50 63.6 C52.5 65.6 55.5 66 58 64 C60 65.8 63 66.4 66.4 64.6 C64.5 55 56 52.6 50 55.4 Z", c, 2),
  horseshoe: (c, skin, [, , , , bottom]) => shape(`M50 56 C44 53.6 37 55.5 36.6 60 V${bottom - 4} L42 ${bottom - 1.6} V61.6 C45 61 48 60.4 50 59.4 C52 60.4 55 61 58 61.6 V${bottom - 1.6} L63.4 ${bottom - 4} V60 C63 55.5 56 53.6 50 56 Z`, c, 2),
  soul: c => shape("M47 67 C48.6 66.4 51.4 66.4 53 67 L51.4 72 C50.8 73 49.2 73 48.6 72 Z", c, 1.8),
  goatee: (c, skin, [, , , , bottom]) => shape(`M41 68 C44 66.4 56 66.4 59 68 C59.6 ${bottom} 55 ${bottom + 5} 50 ${bottom + 5} C45 ${bottom + 5} 40.4 ${bottom} 41 68 Z`, c, 2.2),
  vandyke: (c, skin, [, , , , bottom]) => shape(UPPER_LIP, c, 2) + shape(`M44 68.4 C46 67 54 67 56 68.4 C56.4 ${bottom + 2} 52.4 ${bottom + 9} 50 ${bottom + 10} C47.6 ${bottom + 9} 43.6 ${bottom + 2} 44 68.4 Z`, c, 2),
  circle: (c, skin, [, , , , bottom]) => shape(`M50 55.8 C43 53 36.6 56.4 37 64 C37.4 ${bottom} 43 ${bottom + 3} 50 ${bottom + 3} C57 ${bottom + 3} 62.6 ${bottom} 63 64 C63.4 56.4 57 53 50 55.8 Z`, c, 2.2) + `<ellipse cx="50" cy="63.4" rx="9" ry="4.6" fill="${skin}"/>`,
  strap: (c, skin, face) => shape(jawline(face, 47, 1) + " " + inside(face), c, 2.2),
  chops: (c, skin, face) => {
    const [cheek, jaw, low] = face;
    return mirrored(shape(`M${50 - cheek} 45 C${50 - cheek - .6} 53 ${49 - jaw} ${low - 4} ${49.5 - jaw} ${low} C${51 - jaw} ${low + 4} ${55 - jaw} ${low + 6} ${59 - jaw} ${low + 7.4} C41 66 39 60 33.6 55.6 C31.4 53 30.6 49 30.4 45 Z`, c, 2.2));
  },
  short: (c, skin, face) => wholeBeard(face, c, skin, .6),
  full: (c, skin, face) => wholeBeard(face, c, skin, 3),
  pointed: (c, skin, face) => wholeBeard([face[0], face[1], face[2], 4, face[4]], c, skin, 1.5, 11),
  long: (c, skin, face) => wholeBeard(face, c, skin, 2, 18) + faint(`M44 76 V${face[4] + 13} M50 74 V${face[4] + 16} M56 76 V${face[4] + 13}`),
  forked: (c, skin, face) => shape(`${jawline(face, 47, 1.5).split(" C")[0]} C${49 - face[0]} 60 32 72 35 84 C36 90 40 94 43 95 C46 92 49 86 50 82 C51 86 54 92 57 95 C60 94 64 90 65 84 C68 72 ${51 + face[0]} 60 ${50.6 + face[0]} 47` + cheekline(face), c) + `<ellipse cx="50" cy="63.4" rx="10" ry="5" fill="${skin}"/>`,
  plaited: (c, skin, face) => wholeBeard(face, c, skin, 1.5) + plaitDown([[50, face[4] + 3], [50, face[4] + 11], [50, face[4] + 19]], c, 6.4) + shape(`M46.4 ${face[4] + 24.6} H53.6 V${face[4] + 28} H46.4 Z`, "#d8483f", 1.8) + shape(`M46.8 ${face[4] + 28.2} L45 ${face[4] + 36} H55 L53.2 ${face[4] + 28.2} Z`, c, 2),
  wizard: (c, skin, face) => shape(`${jawline(face, 47, 1.5).split(" C")[0]} C${47 - face[0]} 62 27 78 31 96 C34 110 44 118 50 124 C56 118 66 110 69 96 C73 78 ${53 + face[0]} 62 ${50.6 + face[0]} 47` + cheekline(face), c) + `<ellipse cx="50" cy="63.4" rx="9" ry="4.4" fill="${skin}"/>` + shape(UPPER_LIP, c, 2) + faint("M42 78 C41 90 43 100 46 108 M50 76 V112 M58 78 C59 90 57 100 54 108"),
};
// The inner edge of a thin beard along the jaw, going back the other way
function inside([cheek, jaw, low, chin, bottom]) {
  const c = cheek - 3.6, j = jaw - 4, b = bottom - 4.6;
  return `L${50 + c} 47 C${50 + c} ${low - 6} ${50 + j + 1} ${low - 3} ${50 + j} ${low - 1} C${50 + j - 4} ${low + 6} ${50 + chin * .7} ${b} 50 ${b} C${50 - chin * .7} ${b} ${50 - j + 4} ${low + 6} ${50 - j} ${low - 1} C${50 - j - 1} ${low - 3} ${50 - c} ${low - 6} ${50 - c} 47 Z`;
}
// Lumps down a plait, each overlapping the one before
function plaitDown(points, colour, r) {
  return points.map(([x, y]) => `<ellipse cx="${x}" cy="${y}" rx="${r}" ry="${r * .86}" fill="${colour}" stroke="${LINE}" stroke-width="2.2"/>` + faint(`M${x - r * .5} ${y - r * .45} L${x} ${y + r * .3} L${x + r * .5} ${y - r * .45}`, 1.4)).join("");
}

/* ---------- hair ---------- */
const CAP = "M26.5 44 C22 20 36 11 50 11 C64 11 78 20 73.5 44 C71 34 63 27 50 27 C37 27 29 34 26.5 44 Z";
// Hair over the forehead that joins the hair behind it, so only its lower edge has a line
function fringe(edge, colour) { return fillOnly(`${edge} C76 18 64 12 50 12 C36 12 24 18 26 44 Z`, colour) + shape(edge); }
const CROWN = shape("M26 46 C24 18 36 12 50 12 C64 12 76 18 74 46");   // The line over the top, if the hair behind has none
function shaved(colour, opacity) { return fillOnly("M27 42 C25.6 22 38 15.5 50 15.5 C62 15.5 74.4 22 73 42 C71 31 63 26 50 26 C37 26 29 31 27 42 Z", colour, opacity); }
// Long hair is one shape with a gap for the face, and darker hair showing behind the neck
function behindNeck(colour) { return fillOnly("M25 40 H75 V94 H25 Z", shade(colour, -.28)); }
const LONG_BACK = "M14 103 C20 88 21 66 21 44 C17 15 34 7 50 7 C66 7 83 15 79 44 C79 66 80 88 86 103 C81 109 71 108 67 101";
const WAVY_BACK = "M15 104 C9 98 18 91 15 84 C11 77 21 71 18 63 C15 56 22 50 21 42 C17 15 34 7 50 7 C66 7 83 15 79 42 C78 50 85 56 82 63 C79 71 89 77 85 84 C82 91 91 98 85 104 C79 109 71 107 68 101";
const LONG_SIDES = "C71 86 75.5 66 74 47";
const WAVY_SIDES = "C73 95 66 90 69 83 C73 77 70 71 73 65 C76 58 74 52 74 47";
function longHair(back, right, edge, left, colour, extra) { return [c => behindNeck(c), c => shape(`${back} ${right} ${edge} ${left} Z`, c) + (extra || "")]; }
const LEFT = "C24.5 66 29 86 33 101 C29 108 19 109 14 103", WAVY_LEFT = "C26 52 24 58 27 65 C30 71 27 77 31 83 C34 90 27 95 32 101 C29 107 21 109 15 104";
const BOB_BACK = "M21 44 C17 16 34 8 50 8 C66 8 83 16 79 44 V64 C79 72 70 73 64 69 H36 C30 73 21 72 21 64 Z";
const FULL_FRINGE = "M26 46 C27.4 39 29.6 36.4 32 36 C44 38.6 56 38.6 68 36 C70.4 36.4 72.6 39 74 46";
const COMB = faint("M38 36.6 L37.4 30 M46 37.8 L45.8 30.6 M54 37.8 L54.2 30.6 M62 36.6 L62.6 30");
const CURLS = [[29, 36, 6], [30, 27, 7], [37, 19, 7.5], [47, 15, 8], [58, 16, 8], [67, 22, 7.5], [71, 31, 6.5], [71.5, 38, 5], [42, 24, 6], [52, 24, 6], [61, 25, 6]];
const AFRO = [[50, 14, 11], [35, 17, 11], [65, 17, 11], [24, 28, 11], [76, 28, 11], [20, 42, 10], [80, 42, 10], [25, 54, 9], [75, 54, 9], [50, 34, 26]];

// What hangs behind the head and shoulders, and what goes on top of the head
const HAIR = {
  none: [() => "", () => `<path d="M38 24 C41 21.5 45 20.5 48 20.5" fill="none" stroke="#fff" stroke-opacity=".55" stroke-width="2.6"/>`],
  buzz: [() => "", c => shaved(c, .62)],
  fade: [() => "", c => shaved(c, .4) + shape("M31.5 28 C27.5 16 39 9.5 51 9.5 C64 9.5 73.5 17 69 28.6 C60 24.6 44 30.6 31.5 28 Z", c)],
  short: [() => "", c => shape("M26 44 C21 21 35 11 51 11.5 C68 11.5 79 22 74 44 C73.5 37 71 32 66 28.5 C56 32 45 31 38 25.5 C35 31 28 34 26 44 Z", c)],
  crop: [() => "", c => shape("M26 44 C21 20 36 10.5 50 10.5 C64 10.5 79 20 74 44 C73.4 38.6 72 35 70 32.4 L65.6 34.8 L61 32 L56 35 L51 32 L46 35 L41 32 L36 34.8 L31.4 32 C28.6 35 26.6 39 26 44 Z", c)],
  side: [() => "", c => shape("M26 44 C20.6 23 31 10 50 10 C69 10 79.4 22 74 44 C73 36 70 31.4 66 28 C54 30 42 26.4 35.4 17.4 C36 25 31.4 30 28.6 34.6 C27 37.4 26.4 40.6 26 44 Z", c) + faint("M35.4 17.4 C42 14 52 13 60 15")],
  slick: [() => "", c => shape("M27 42 C22 22 35 8 50 8 C65 8 78 22 73 42 C71.5 32 65 24.5 50 24.5 C35 24.5 28.5 32 27 42 Z", c) + faint("M38 25.6 C38.4 19 41 14 45 10.6 M50 23.6 V10.4 M62 25.6 C61.6 19 59 14 55 10.6 M30.6 31 C29.6 25 32 19 36 15 M69.4 31 C70.4 25 68 19 64 15")],
  quiff: [() => "", c => shape("M26.5 43 C24 31 27 25 32 22 C29 9 46 2 61 6.5 C75 9 78 24 73.5 43 C72.5 35 70 31 66 27.5 C55 30.5 43 30 34 27.5 C30 31 27.5 36 26.5 43 Z", c)],
  pompadour: [() => "", c => shape("M26.5 43 C23 32 25.6 25 29.6 21.6 C24 6 45 -1.6 62 1.6 C79 5 80 25 73.5 43 C72.5 35 70 30.4 66.4 27.6 C56 30 42 29 33.6 26.6 C30 31 27.5 36 26.5 43 Z", c) + faint("M34 23 C31 12 46 5.6 60 8.4 C67 10 69 15 66 19 M41 24 C40 17 49 13 56 14.4", 1.8)],
  spiky: [() => "", c => shape("M26 43 L20 30 L29 27.5 L25 14 L38 18 L43 5 L52 15.5 L63 5.5 L65 18 L77 14 L72.5 27.5 L80 31 L74 43 C73 36 69 31 64 29.5 L57 34 L50 28.5 L43 34 L36 29.5 C31 31 27 36 26 43 Z", c)],
  messy: [() => "", c => shape("M26 45 C19 38 18 29 23 25 C19 19 25 13 31 14.6 C32 7 42 6 45.6 9.4 C50 3 60 4 62 9.6 C69 7 76 13 74 18.6 C81 21 82 31 77 35 C78 39 76 42 74 45 C73 39 71 35 67 32 C65.4 35.4 61.6 35.6 60 32 C57.4 36.4 52 36.4 50 32.4 C47.4 36.4 42 36 40 31.6 C37.6 35.6 33.6 35.4 31.6 33 C28.4 36.4 27 41 26 45 Z", c)],
  curtains: [() => "", c => shape("M26 48 C19 22 34 9 50 12 C66 9 81 22 74 48 C73 38 61 34.6 50 20 C39 34.6 27 38 26 48 Z", c) + faint("M50 20 V13")],
  flat: [() => "", c => shape("M26.5 43 C24 34 23.6 20 24.6 7 C40 4.4 60 4.4 75.4 7 C76.4 20 76 34 73.5 43 C72.5 36 70.5 31 67.5 28.5 C56 26.5 44 26.5 32.5 28.5 C29.5 31 27.5 36 26.5 43 Z", c)],
  mohawk: [() => "", c => shaved(c, .3) + shape("M42.4 28 C36 14 41 0 50 -1 C59 0 64 14 57.6 28 C54 24.6 46 24.6 42.4 28 Z", c) + faint("M47 22 C45.6 14 46.4 8 48.6 4 M53 22 C54.4 14 53.6 8 51.4 4")],
  curlytop: [() => "", c => shaved(c, .4) + cluster([[34, 23, 6], [38, 16, 6.6], [47, 12, 7], [57, 12.6, 7], [65, 17.6, 6.6], [67, 24.6, 5.4], [42, 23, 6], [51, 22, 6.4], [60, 23, 6]], c)],
  curly: [() => "", c => cluster(CURLS, c)],
  afro: [c => cluster(AFRO, c), c => fringe("M26 44 C30 33 38 27.5 50 27.5 C62 27.5 70 33 74 44", c)],
  receding: [() => "", c => shape("M26.5 45 C21 23 34 11 50 11 C66 11 79 23 73.5 45 C72.8 36 71.4 27 64.4 18.6 C62.6 24.6 57 26.6 50 26.2 C43 26.6 37.4 24.6 35.6 18.6 C28.6 27 27.2 36 26.5 45 Z", c)],
  sides: [() => "", c => `<path d="M42 21.4 C45 19.8 49 19.4 52 19.8" fill="none" stroke="#fff" stroke-opacity=".55" stroke-width="2.6"/>` + mirrored(shape("M28 50 C24 44.6 23.6 36 27.2 29.4 C30 34 31 41 30 47.4 Z", c, 2.2))],
  topknot: [c => dot(50, 6, 7.4, c), c => shape(CAP, c) + faint("M40 27.6 C41 21 44 16 48 13 M60 27.6 C59 21 56 16 52 13")],
  cornrows: [c => strand("M32 58 V78", c, 3) + strand("M68 58 V78", c, 3) + strand("M39 60 V82", c, 3) + strand("M61 60 V82", c, 3), c => shape("M26.5 45 C21.6 21 36 11 50 11 C64 11 78.4 21 73.5 45 C71 34 63 25.6 50 25.6 C37 25.6 29 34 26.5 45 Z", c) + `<path d="M30 33 C29.4 25 34 17.6 40 14.4 M37 28.4 C37 22 40 16 45 12.6 M45.6 26 C45.6 21 47 16 49 12.2 M54.4 26 C54.4 21 53 16 51 12.2 M63 28.4 C63 22 60 16 55 12.6 M70 33 C70.6 25 66 17.6 60 14.4" fill="none" stroke="${shade(c, .45)}" stroke-width="1.5" stroke-dasharray="2 2.2"/>`],
  locs: [c => ["M20 40 C15 54 17 68 15 82", "M80 40 C85 54 83 68 85 82", "M27 46 C23 60 25 74 23 90", "M73 46 C77 60 75 74 77 90", "M34 56 V92", "M66 56 V92"].map(d => strand(d, c, 5)).join(""), c => shape("M23 46 C16 19 35 8 50 8 C65 8 84 19 77 46 C74 34 63 27 50 27 C37 27 26 34 23 46 Z", c) + faint("M36 29 C35 21 38 14 43 10 M45.6 27 C45 20 46 14 48 9.6 M54.4 27 C55 20 54 14 52 9.6 M64 29 C65 21 62 14 57 10 M27.6 37 C26 28 28 20 33 15 M72.4 37 C74 28 72 20 67 15")],
  pixie: [() => "", c => shape("M26 52 C17 24 33 9 51 9.6 C71 9.6 83 26 74 52 C74.6 43 72.6 37.4 69 33 C58 37 44 34.6 36 23 C36.6 32 33 37 29.6 42 C27.6 45 26.6 48 26 52 Z", c)],
  bob: [c => shape(BOB_BACK, c), c => fringe("M26 46 C28 39 40 34 50 20 C60 34 72 39 74 46", c)],
  bobfringe: [c => shape(BOB_BACK, c), c => fringe(FULL_FRINGE, c) + COMB],
  wavybob: [c => shape("M20 42 C17 15 34 7 50 7 C66 7 83 15 80 42 C78 48 86 54 82 60 C80 65 86 70 80 75 C74 79 68 76 64 71 H36 C32 76 26 79 20 75 C14 70 20 65 18 60 C14 54 22 48 20 42 Z", c), c => fringe("M26 50 C26 41 33 38 36.4 22 C46 34 66 32 74 50", c)],
  long: longHair(LONG_BACK, LONG_SIDES, "C72 38 60 34 50 20 C40 34 28 38 26 47", LEFT),
  longfringe: longHair(LONG_BACK, LONG_SIDES, "C72.6 39 70.4 36.4 68 36 C56 38.6 44 38.6 32 36 C29.6 36.4 27.4 39 26 47", LEFT, null, COMB),
  swept: longHair(LONG_BACK, LONG_SIDES, "C74 36 60 36 34 19.6 C36 30 27 36 26 47", LEFT),
  wavy: longHair(WAVY_BACK, WAVY_SIDES, "C72 38 60 34 50 20 C40 34 28 38 26 47", WAVY_LEFT),
  curls: [c => behindNeck(c), c => cluster([[21, 44, 8], [18, 55, 8.4], [21, 66, 8.4], [17, 77, 8.4], [21, 88, 8.4], [24, 98, 7], [79, 44, 8], [82, 55, 8.4], [79, 66, 8.4], [83, 77, 8.4], [79, 88, 8.4], [76, 98, 7], [23, 33, 8], [77, 33, 8], [28, 22, 8.6], [38, 14.6, 8.6], [50, 12, 8.8], [62, 14.6, 8.6], [72, 22, 8.6], [40, 23, 6], [50, 22, 6], [60, 23, 6]], c)],
  halfup: [c => dot(50, 5.6, 7, c) + behindNeck(c), c => shape(`${LONG_BACK} ${LONG_SIDES} C71 34 63 26 50 26 C37 26 29 34 26 47 ${LEFT} Z`, c) + faint("M38 28.4 C39 21 43 15 48 11.6 M62 28.4 C61 21 57 15 52 11.6")],
  ponytail: [c => shape("M64 16 C82 8 97 24 93 46 C92 58 87 68 79 72 C82 58 80 42 68 32 Z", c), c => shape(CAP, c)],
  highpony: [c => shape("M44 10 C40 -4 62 -4 70 6 C86 14 92 40 84 66 C80 74 74 74 72 68 C78 46 74 24 56 12 Z", c), c => shape(CAP, c) + shape("M44.6 11.6 C46 7.4 54 7.4 55.4 11.6 Z", "#d8483f", 2) + faint("M40 27.6 C41 21 44 16 48 13 M60 27.6 C59 21 56 16 52 13")],
  bunches: [c => mirrored(shape("M27 24 C14 14 3 26 7 44 C8 56 14 66 20 68 C24 56 24 42 28 34 Z", c)), c => fringe("M26 46 C28 38 40 33 50 20 C60 33 72 38 74 46", c) + CROWN + faint("M50 20 V13") + mirrored(dot(25, 29, 3.4, "#d8483f", 2))],
  plaits: [c => behindNeck(c), c => fringe("M26 46 C28 38 40 33 50 20 C60 33 72 38 74 46", c) + CROWN + mirrored(plaitDown([[23, 54], [21.6, 63], [20.6, 72], [20, 81], [20, 90]], c, 6.2) + shape("M16.6 96 L15 105 H25 L23.4 96 Z", c, 2) + shape("M16.4 94 H23.6 V97 H16.4 Z", "#d8483f", 1.8))],
  plait: [c => fillOnly("M50 44 H75 V94 H58 Z", shade(c, -.28)), c => fringe("M26 48 C28 36 34 34 38 21 C48 33 68 33 74 46", c) + CROWN + plaitDown([[74, 56], [77, 65], [77, 74], [75, 83], [72, 92]], c, 7) + shape("M66 100 L63 110 L74 110 L73 100 Z", c, 2) + shape("M65.6 97.6 H73.6 V101 H65.6 Z", "#d8483f", 1.8)],
  bun: [c => dot(50, 9.5, 9, c), c => shape(CAP, c)],
  buns: [c => mirrored(dot(27, 14, 9.4, c) + faint("M22 14 C22 9 30 8 32 13 C32 17 27 18 26 15")), c => shape(CAP, c) + faint("M50 26.6 V12")],
};

const OVER_THE_EARS = ["bob", "bobfringe", "wavybob", "long", "longfringe", "swept", "wavy", "curls"];

/* ---------- glasses ---------- */
const LENS = `fill="#fff" fill-opacity=".28" stroke="${LINE}" stroke-width="2.2"`;
// One lens, drawn for the left of the picture, then the same on the right, with a bridge and arms
function frames(lens, bridge, arms) { return mirrored(lens + shape(arms || "M31.5 46 L27.5 44.5", null, 2)) + shape(bridge || "M48.5 46.5 C49.3 45.5 50.7 45.5 51.5 46.5", null, 2); }
const GLASSES = {
  none: "",
  round: frames(`<circle cx="40" cy="47" r="8.5" ${LENS}/>`),
  oval: frames(`<ellipse cx="40" cy="47" rx="8.8" ry="6.2" ${LENS}/>`),
  square: frames(`<rect x="31.5" y="40" width="17" height="13.5" rx="3" ${LENS}/>`),
  rectangle: frames(`<rect x="30.8" y="42.4" width="17.8" height="9.6" rx="1.8" ${LENS}/>`),
  hexagon: frames(`<path d="M35.6 39.6 H44.4 L48.8 47 L44.4 54.4 H35.6 L31.2 47 Z" ${LENS}/>`),
  cateye: frames(`<path d="M48.4 44.6 C48 51 44.4 54 40 54 C34.6 54 32 50.4 31.2 46 L27.4 38.4 C34 40.8 42 39.8 46.4 40.8 C48 41.2 48.6 42.6 48.4 44.6 Z" ${LENS}/>`, null, "M30 43.6 L27 43.8"),
  aviator: frames(`<path d="M31 43 C31 41 32.4 40.2 35 40.2 H44.6 C47.4 40.2 48.6 41.6 48.2 44 C47.4 50.4 43.6 55.8 39 55.8 C33.6 55.8 31 49.6 31 43 Z" fill="#8a5a33" fill-opacity=".4" stroke="${LINE}" stroke-width="1.8"/>`, "M46 40.2 H54 M48.2 45 C49.2 44.2 50.8 44.2 51.8 45", "M31.2 43.6 L27.5 43.4"),
  halfmoon: frames(`<path d="M31.6 49.4 H48 C48 59 31.6 59 31.6 49.4 Z" ${LENS}/>`, "M48 50.2 C49.2 49 50.8 49 52 50.2", "M31.6 49.6 L27.4 46"),
  sun: frames(`<path d="M31.5 41 H48.5 V47 C48.5 57 31.5 57 31.5 47 Z" fill="${LINE}" stroke="${LINE}" stroke-width="2.2"/>`) + `<path d="M35.5 44.5 L38.5 44.5 M55.5 44.5 L58.5 44.5" stroke="#fff" stroke-opacity=".6" stroke-width="1.8"/>`,
};

/* ---------- clothes ---------- */
const BODY = "M44 48 V60 C44 64 39.5 65.2 35 66.2 C31.5 67 29.5 67.7 27.4 68.4 C18.5 71 15 79 13 108 H87 C85 79 81.5 71 72.6 68.4 C70.5 67.7 68.5 67 65 66.2 C60.5 65.2 56 64 56 60 V48 Z";
const ARMS = "M25.4 84 L23.6 108 M74.6 84 L76.4 108";
// The rest of a garment, from the right of its neckline round to the left of it
const LONG_SLEEVES = "C65 66.3 69.5 67.2 72.8 68.2 C82 70.8 85.8 79 87.8 108 H12.2 C14.2 79 18 70.8 27.2 68.2 C30.5 67.2 35 66.3 39.5 65.2 Z";
const SHORT_SLEEVES = "C65 66.3 69.5 67.2 72.8 68.2 C80.8 70.4 84.8 78 86.9 90 L75.6 92.4 L75 108 H25 L24.4 92.4 L13.1 90 C15.2 78 19.2 70.4 27.2 68.2 C30.5 67.2 35 66.3 39.5 65.2 Z";
const CUFFS = "M24.4 92.4 L25.4 83 M75.6 92.4 L74.6 83";
function strap(d, colour) { return strand(d, colour, 1.9); }

// Each garment is what shows behind the neck, and what goes over the body. `cloth` may have a
// pattern, while `plain` is always one colour
const TOPS = {
  vneck: ["", (cloth, plain) => shape("M39.5 65.2 L50 81 L60.5 65.2 " + SHORT_SLEEVES, cloth, 2) + faint("M36.6 66 L50 86 L63.4 66") + shape(CUFFS, null, 1.8)],
  uneck: ["", (cloth, plain) => shape("M39.5 65.2 C39.5 83 60.5 83 60.5 65.2 " + SHORT_SLEEVES, cloth, 2) + faint("M36.6 66 C36.6 87.6 63.4 87.6 63.4 66") + shape(CUFFS, null, 1.8)],
  shirt: ["", (cloth, plain) => shape("M39.5 65.2 L50 76 L60.5 65.2 " + LONG_SLEEVES, cloth, 2) + shape(ARMS, null, 1.8) + shape("M50 76 V108", null, 1.8)
    + mirrored(shape("M41.4 61.4 L50 75.6 L41.6 82 L34.6 66.4 Z", plain, 2)) + [85, 93.6, 102].map(y => dot(53, y, 1.2, "#fff", 1.2)).join("")],
  jumper: ["", (cloth, plain, dark) => shape("M39.5 65.2 C42 72 58 72 60.5 65.2 " + LONG_SLEEVES, cloth, 2) + shape(ARMS, null, 1.8)
    + shape("M40 62.6 C42 70.4 58 70.4 60 62.6 L63.8 65.8 C61 77.6 39 77.6 36.2 65.8 Z", dark, 2) + faint("M42.4 69.4 L40.4 73 M46.2 71.4 L45.2 75.4 M50 72 V76 M53.8 71.4 L54.8 75.4 M57.6 69.4 L59.6 73", 1.3)],
  hoodie: [dark => shape("M31 67 C24 56 29 45 40 43 H60 C71 45 76 56 69 67 Z", dark, 2), (cloth, plain, dark) => shape("M39.5 65.2 C42 76 58 76 60.5 65.2 " + LONG_SLEEVES, cloth, 2) + shape(ARMS, null, 1.8)
    + mirrored(shape("M32 66.6 C30 59 35.6 55.6 40 59 C41 67 45 73 50 75.6 C48 82 36 78 32 66.6 Z", plain, 2)) + shape("M35 108 L38.6 97 H61.4 L65 108", null, 1.8)
    + `<path d="M46 78 V90 M54 78 V87" fill="none" stroke="#fff" stroke-width="2"/>`],
  top1: ["", (cloth, plain) => shape(ARMS, null, 1.8) + mirrored(strap("M35.4 80 L36.4 66.4", plain)) + shape("M34 80 C38 77.4 45 77.4 50 81.6 C55 77.4 62 77.4 66 80 L74.6 85 L75 108 H25 L25.4 85 Z", cloth, 2)],
  top2: ["", (cloth, plain) => shape("M17 81 C17.6 76.4 20 73.6 24 73.2 C36 80 64 80 76 73.2 C80 73.6 82.4 76.4 83 81 L85 92 C81 94 78 93.4 75 92 V108 H25 V92 C22 93.4 19 94 15 92 Z", cloth, 2) + shape("M16.2 86 Q22 91.4 28 87.8 Q35 93 42 89.4 Q50 94 58 89.4 Q65 93 72 87.8 Q78 91.4 83.8 86", null, 1.8)],
  top3: ["", (cloth, plain, dark) => shape(ARMS, null, 1.8) + shape("M43.6 62 L33.4 82 C30.6 84.4 27.6 85.6 25 86.6 V108 H75 V86.6 C72.4 85.6 69.4 84.4 66.6 82 L56.4 62 C54 66 46 66 43.6 62 Z", cloth, 2) + shape("M43.6 59.4 C46 63.6 54 63.6 56.4 59.4 V63.4 C54 67.8 46 67.8 43.6 63.4 Z", dark, 1.8)],
  top4: ["", (cloth, plain) => shape("M35 66.2 V80 H65 V66.2 L70 67.4 L75 84 V108 H25 V84 L30 67.4 Z", cloth, 2) + mirrored(shape("M31 67 C19 65.4 9.6 74 11.6 87 C16 91.6 22 91.4 26.4 88.6 C25.4 80 27.6 73 31 67 Z", cloth, 2) + faint("M24 71 C20 75 18.4 80 18.6 85 M28 71.6 C25 76 23.6 81 23.6 86"))],
  top5: ["", (cloth, plain, dark) => shape("M39.5 65.2 L51 83 L60.5 65.2 " + SHORT_SLEEVES, cloth, 2) + shape(CUFFS + " M60.5 65.2 C57 78 46 88 27 91.6", null, 1.8) + shape("M28 91.6 L19.6 87.6 L20 96.4 Z M28 91.6 L22.6 103 L30.6 102 Z", plain, 1.8) + dot(28.6, 91.6, 2.6, dark, 1.8)],
  top6: ["", (cloth, plain, dark) => shape(ARMS, null, 1.8) + shape("M39.5 65.2 C42 72 58 72 60.5 65.2 L68.4 67 C69.4 74 71.6 80 75 84.6 V108 H25 V84.6 C28.4 80 30.6 74 31.6 67 Z", cloth, 2)
    + mirrored(shape("M39.8 63.8 C41 69 45.6 71 50 71.4 C50.4 78.6 38.6 80.4 33.6 71.6 C33.6 68.6 35 66.4 36.6 65.8 Z", shade("#ffffff", -.02), 2)) + [82, 91, 100].map(y => dot(50, y, 1.3, dark, 1.3)).join("")],
};
const STAR = "l1.2 2.5 l2.7 .4 l-2 1.9 l.5 2.7 l-2.4 -1.3 l-2.4 1.3 l.5 -2.7 l-2 -1.9 l2.7 -.4 Z", HEART = "c-3.6 -2.2 -3.4 -5.4 -1.4 -5.4 c.8 0 1.4 .7 1.4 1.3 c0 -.6 .6 -1.3 1.4 -1.3 c2 0 2.2 3.2 -1.4 5.4 Z";
// A tile of each pattern: its width and height, what is on it, and how far to turn it
const PATTERNS = {
  stripes: [9, 9, p => `<rect width="9" height="4.2" fill="${p}"/>`],
  pinstripes: [5.4, 5.4, p => `<rect width="1.3" height="5.4" fill="${p}"/>`],
  diagonal: [8, 8, p => `<rect width="3.8" height="8" fill="${p}"/>`, 45],
  gingham: [8, 8, p => `<rect width="4" height="8" fill="${p}" fill-opacity=".5"/><rect width="8" height="4" fill="${p}" fill-opacity=".5"/>`],
  tartan: [15, 15, p => `<path d="M3.5 0 V15 M0 3.5 H15" stroke="${p}" stroke-opacity=".5" stroke-width="4.6"/><path d="M10.6 0 V15 M0 10.6 H15" stroke="${p}" stroke-width="1.1"/>`],
  dots: [9, 9, p => `<circle cx="2.4" cy="2.4" r="1.6" fill="${p}"/><circle cx="6.9" cy="6.9" r="1.6" fill="${p}"/>`],
  stars: [14, 14, p => `<path d="M4 1 ${STAR} M11 7.4 ${STAR}" fill="${p}"/>`],
  hearts: [12, 12, p => `<path d="M3.4 6.4 ${HEART} M9.4 12 ${HEART}" fill="${p}"/>`],
  flowers: [15, 15, p => [[4, 4], [11.5, 11.5]].map(([x, y]) => [[0, -2], [1.9, -.6], [1.2, 1.6], [-1.2, 1.6], [-1.9, -.6]].map(([a, b]) => `<circle cx="${x + a}" cy="${y + b}" r="1.35" fill="${p}"/>`).join("") + `<circle cx="${x}" cy="${y}" r="1.1" fill="#f0b92f"/>`).join("")],
  zigzag: [9, 9, p => `<path d="M-1 5.6 L2.25 2.4 L6.75 6.8 L10 3.6" fill="none" stroke="${p}" stroke-width="2.1"/>`],
  diamonds: [12, 16, p => `<path d="M6 0 L12 8 L6 16 L0 8 Z" fill="${p}" fill-opacity=".75"/>`],
  waves: [12, 8, p => `<path d="M-3 4 Q0 0 3 4 T9 4 T15 4" fill="none" stroke="${p}" stroke-width="1.9"/>`],
  camo: [26, 24, p => `<path d="M2 4 C6 0 12 2 11 6 C15 8 12 13 7 11 C3 12 -1 8 2 4 Z M17 13 C22 10 26 14 23 18 C22 22 15 22 14 18 C13 15 15 14 17 13 Z" fill="${p}" fill-opacity=".7"/><path d="M17 1 C21 -1 25 3 22 6 C19 9 14 5 17 1 Z M3 16 C8 14 11 18 8 21 C4 24 -1 19 3 16 Z" fill="${LINE}" fill-opacity=".45"/>`],
};

/* ---------- whole pictures ---------- */
const CROPS = { head: "20 1 60 60", body: "20 42 58 58" };
let drawn = 0;   // Each picture's pattern needs a name of its own on the page

function picture(inside, name, crop) {
  const box = document.createElement("span");
  box.innerHTML = `<svg viewBox="${CROPS[crop] || "0 0 100 100"}" preserveAspectRatio="xMidYMid slice" class="avatar" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inside}</svg>`;
  const svg = box.firstChild;
  if (name) { svg.removeAttribute("aria-hidden"); svg.setAttribute("role", "img"); svg.setAttribute("aria-label", name); }
  return svg;
}

function draw(look, { name, crop } = {}) {
  const a = clean(look), age = AGES[a.age], face = FACES[a.face].map((size, i) => size + age.face[i]), skin = a.skin, hair = a.hairColour, man = a.gender === "man";
  const [behind, onTop] = HAIR[a.hair], [back, garment] = TOPS[a.top], dark = shade(a.topColour, -.16);
  const id = "avatar-cloth-" + (++drawn);
  let cloth = a.topColour, tile = "";
  if (a.pattern !== "plain") {
    const [width, height, inside, turn] = PATTERNS[a.pattern];
    tile = `<defs><pattern id="${id}" width="${width}" height="${height}" patternUnits="userSpaceOnUse"${turn ? ` patternTransform="rotate(${turn})"` : ""}><rect width="${width}" height="${height}" fill="${cloth}"/>${inside(a.patternColour)}</pattern></defs>`;
    cloth = `url(#${id})`;
  }
  const onHead = parts => `<g transform="${HEAD}">${parts}</g>`;
  // Men have the same body, only wider
  const onBody = parts => man ? `<g transform="translate(-8 0) scale(1.16 1)">${parts}</g>` : parts;
  const ear = EARS[a.ears](50 - face[0] - .4, skin);
  return picture([
    tile, `<rect width="100" height="100" fill="${a.background}"/>`,
    onHead(behind(hair)),
    onBody((back ? back(dark) : "") + shape(BODY, skin, 2) + fillOnly("M44.8 55 H55.2 V59 C54 63.6 46 63.6 44.8 59 Z", LINE, .16) + garment(cloth, a.topColour, dark)),
    onHead([
      OVER_THE_EARS.includes(a.hair) ? "" : mirrored(ear), shape(headShape(face), skin), age.skin(face, skin),
      BEARDS[a.beard](hair, skin, face), SMILE, NOSES[a.nose], BROWS[a.brows](shade(hair, -.3), man),
      eye(40, age.eyes) + eye(60, age.eyes), age.lids ? age.lids(skin) : "", man ? "" : LASHES, onTop(hair), GLASSES[a.glasses],
    ].join("")),
  ].join(""), name, crop);
}

function bot(name) {
  const metal = "#c3ced9", dull = "#93a3b3", glow = "#5fe3cf";
  return picture([
    `<rect width="100" height="100" fill="#d5dde6"/>`,
    shape("M13 106 C14 87 28 81 50 81 C72 81 86 87 87 106 Z", dull),
    shape("M42 72 V83 H58 V72 Z", metal), shape("M42 77.5 H58", null, 1.8),
    dot(50, 93, 3.4, "#f0b92f", 2),
    shape("M50 24 V13"), dot(50, 10.5, 4.6, "#f26b5e"),
    shape("M26 41 H21 C19 41 18 42 18 44 V54 C18 56 19 57 21 57 H26 Z M74 41 H79 C81 41 82 42 82 44 V54 C82 56 81 57 79 57 H74 Z", dull),
    `<rect x="25" y="23" width="50" height="51" rx="14" fill="${metal}" stroke="${LINE}" stroke-width="2.4"/>`,
    `<rect x="31.5" y="33" width="37" height="31" rx="9" fill="#1d3038" stroke="${LINE}" stroke-width="2.2"/>`,
    dot(42, 45, 4, glow, 0), dot(58, 45, 4, glow, 0), dot(43.3, 43.7, 1.2, "#fff", 0), dot(59.3, 43.7, 1.2, "#fff", 0),
    `<path d="M43 54.5 C45.5 58.5 54.5 58.5 57 54.5" fill="none" stroke="${glow}" stroke-width="2.6"/>`,
    `<path d="M33 28.5 C35.5 27 38.5 26.8 42 26.8" fill="none" stroke="#fff" stroke-opacity=".7" stroke-width="2.2"/>`,
  ].join(""), name);
}
function initial(text) {
  const n = document.createElement("span"); n.className = "avatar initial"; n.setAttribute("aria-hidden", "true");
  n.textContent = (text || "?").trim().charAt(0).toUpperCase(); return n;
}

return { CHOICES, COLOURS, clean, random, draw, bot, initial };
})();
