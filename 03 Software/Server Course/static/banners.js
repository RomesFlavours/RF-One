/* Course card banners: simple original illustrations, one per course, in the
   RF One palette. Each returns an SVG string sized to fill the card top. */
window.RF_BANNERS = (function () {
  const O = "#5d6d2f", O2 = "#7c8f52", CREAM = "#f3ecd8", T = "#b23a26", G = "#e2b33c", INK = "#2f3a1f", SKY = "#dfe8d3", W = "#ffffff";
  const wrap = (bg, body) => `<svg viewBox="0 0 400 150" preserveAspectRatio="xMidYMid slice" xmlns="http://www.w3.org/2000/svg" aria-hidden="true"><rect width="400" height="150" fill="${bg}"/>${body}</svg>`;
  function arches(x, y, n, w, h, fill) {
    let s = "";
    for (let i = 0; i < n; i++) s += `<path d="M${x + i * w + 3} ${y + h} v-${h - w / 2} a${w / 2 - 3} ${w / 2 - 3} 0 0 1 ${w - 6} 0 v${h - w / 2} z" fill="${fill}"/>`;
    return s;
  }
  return {
    // The Service at Rome's Flavours: eight illustrations of its own, used nowhere else.
    // The Management Course: five of its own.
    w1: wrap("#e8e4d4", `<rect x="0" y="126" width="400" height="24" fill="${INK}"/><path d="M200 22 V118 M166 124 h68" stroke="${O}" stroke-width="7" stroke-linecap="round"/><path d="M112 46 L288 34" stroke="${O}" stroke-width="6" stroke-linecap="round"/><path d="M112 46 l-26 44 h52z M288 34 l-26 44 h52z" fill="none" stroke="${O2}" stroke-width="3"/><path d="M80 90 h64 q-8 20 -32 20 q-24 0 -32 -20z" fill="${G}"/><path d="M256 78 h64 q-8 20 -32 20 q-24 0 -32 -20z" fill="${T}"/>`),
    w2: wrap("#dce6e3", `<circle cx="200" cy="75" r="62" fill="${W}" stroke="${INK}" stroke-width="5"/><circle cx="200" cy="75" r="46" fill="none" stroke="${O2}" stroke-width="2" stroke-dasharray="3 8"/><path d="M200 75 L232 34 L212 84z" fill="${T}"/><path d="M200 75 L168 116 L188 66z" fill="${O}"/><circle cx="200" cy="75" r="6" fill="${INK}"/><path d="M60 110 q30 -40 60 -10 M280 50 q40 30 70 -10" stroke="${G}" stroke-width="4" fill="none" stroke-dasharray="8 8"/>`),
    w3: wrap("#f0dfcf", `<rect x="0" y="128" width="400" height="22" fill="#8a5a36"/>` + [[84, 88], [150, 70], [216, 50], [282, 28]].map(([x, y], i) => `<rect x="${x}" y="${y}" width="52" height="${128 - y}" rx="4" fill="${[O2, G, T, O][i]}"/>`).join("") + `<path d="M74 70 L140 50 L206 30 L262 14" stroke="${INK}" stroke-width="4" fill="none" stroke-linecap="round" stroke-dasharray="10 8"/>`),
    w4: wrap("#e4e0ee", `<path d="M200 16 a42 42 0 0 1 24 76 q-6 6 -6 16 h-36 q0 -10 -6 -16 a42 42 0 0 1 24 -76z" fill="${G}"/><path d="M184 114 h32 M186 124 h28 M192 134 h16" stroke="${INK}" stroke-width="6" stroke-linecap="round"/><path d="M186 92 l-6 -26 l12 8 l8 -10 l8 10 l12 -8 l-6 26" stroke="${W}" stroke-width="4" fill="none" stroke-linejoin="round"/><path d="M110 58 h26 M264 58 h26 M128 18 l18 14 M272 18 l-18 14" stroke="${T}" stroke-width="5" stroke-linecap="round"/>`),
    w5: wrap("#d9dfe8", `<path d="M0 150 L90 60 L150 112 L230 34 L330 128 L360 100 L400 140 V150z" fill="${O2}"/><path d="M230 34 l26 24 l-18 8 l-10 -10 l-16 12 l-6 -8z" fill="${W}"/><path d="M230 34 V10 l26 8 l-26 8" fill="${T}" stroke="${INK}" stroke-width="3" stroke-linejoin="round"/><path d="M20 146 q70 -10 90 -30 q30 -20 70 0 q40 10 46 -50" stroke="${CREAM}" stroke-width="4" fill="none" stroke-dasharray="9 8"/>`),
    // S1 Welcome the guests: a hanging trattoria sign with olive branches.
    s1: wrap("#f2ead9",
      `<path d="M0 26 H400" stroke="${INK}" stroke-width="7"/><path d="M142 26 V50 M258 26 V50" stroke="${INK}" stroke-width="3"/>` +
      `<rect x="92" y="48" width="216" height="64" rx="14" fill="${O}"/><rect x="99" y="55" width="202" height="50" rx="9" fill="none" stroke="${G}" stroke-width="2"/>` +
      `<text x="200" y="90" font-family="Georgia,serif" font-style="italic" font-size="31" fill="${CREAM}" text-anchor="middle">Benvenuti</text>` +
      [[50, 1], [350, -1]].map(([x, d]) => `<g transform="translate(${x},84) scale(${d},1)"><path d="M-22 42 Q0 4 26 -30" stroke="${O2}" stroke-width="3" fill="none"/>` +
        [[-14, 28, 40], [-4, 10, 30], [8, -8, 25], [18, -22, 20]].map(([a, b, r]) => `<ellipse cx="${a + 9}" cy="${b + 6}" rx="11" ry="4.5" fill="${O2}" transform="rotate(${r} ${a + 9} ${b + 6})"/><ellipse cx="${a - 9}" cy="${b - 3}" rx="11" ry="4.5" fill="${O2}" transform="rotate(-70 ${a - 9} ${b - 3})"/>`).join("") + `</g>`).join("")),
    // S2 Help guests choose: an open menu and a pepper mill.
    s2: wrap("#eadfd0",
      `<rect x="0" y="126" width="400" height="24" fill="#8a5a36"/>` +
      `<path d="M190 34 Q136 14 78 30 V120 Q136 104 190 124z" fill="${W}" stroke="${T}" stroke-width="4" stroke-linejoin="round"/><path d="M190 34 Q244 14 302 30 V120 Q244 104 190 124z" fill="${CREAM}" stroke="${T}" stroke-width="4" stroke-linejoin="round"/>` +
      `<text x="134" y="56" font-family="Georgia,serif" font-style="italic" font-size="20" fill="${T}" text-anchor="middle">Menù</text><path d="M98 70 h72 M98 82 h58 M98 94 h68" stroke="${O2}" stroke-width="3" stroke-linecap="round"/>` +
      `<path d="M212 52 h68 M212 64 h50 M212 76 h64 M212 88 h44 M212 100 h60" stroke="${O2}" stroke-width="3" stroke-linecap="round"/>` +
      `<circle cx="346" cy="30" r="8" fill="${INK}"/><path d="M330 42 q16 -10 32 0 l-6 22 q-10 6 -20 0z" fill="${INK}"/><path d="M337 66 q9 4 18 0 l8 60 h-34z" fill="#5b3a22"/>` +
      [[318, 118], [310, 124], [374, 120], [382, 125]].map(([x, y]) => `<circle cx="${x}" cy="${y}" r="3" fill="${INK}"/>`).join("")),
    // S3 Take and enter the order: the table from above with numbered seats, and the POS.
    s3: wrap("#dfe6ea",
      `<circle cx="128" cy="76" r="44" fill="${W}" stroke="${O}" stroke-width="4"/>` +
      [[128, 16], [186, 76], [128, 136], [70, 76]].map(([x, y]) => `<circle cx="${x}" cy="${y}" r="13" fill="${O}"/><circle cx="${128 + (x - 128) * .48}" cy="${76 + (y - 76) * .48}" r="9" fill="none" stroke="${O2}" stroke-width="3"/>`).join("") +
      `<path d="M206 76 h34 m-9 -8 l9 8 l-9 8" stroke="${INK}" stroke-width="4" fill="none" stroke-linecap="round" stroke-linejoin="round"/>` +
      `<rect x="258" y="24" width="106" height="78" rx="8" fill="${INK}"/><rect x="266" y="32" width="90" height="62" rx="3" fill="${SKY}"/>` +
      [0, 1, 2].map(i => [0, 1].map(j => `<rect x="${272 + i * 28}" y="${38 + j * 26}" width="22" height="20" rx="3" fill="${[O2, G, T, CREAM, O2, O][i + j * 3]}"/>`).join("")).join("") +
      `<path d="M300 102 h22 l8 26 h-38z" fill="${O}"/><rect x="274" y="126" width="74" height="8" rx="4" fill="${INK}"/>`),
    // S4 Serve water and drinks: a carafe pouring water.
    s4: wrap("#d8e8ea",
      `<rect x="0" y="130" width="400" height="20" fill="${W}"/><path d="M0 130 h400" stroke="#9fc3c9" stroke-width="3"/>` +
      `<g transform="rotate(-58 170 50)"><path d="M156 6 h28 v24 q24 18 24 46 v26 q0 8 -8 8 h-60 q-8 0 -8 -8 v-26 q0 -28 24 -46z" fill="${W}" stroke="#4f8791" stroke-width="3"/><path d="M133 74 h74 v26 q0 7 -8 7 h-58 q-8 0 -8 -7z" fill="#8cc4cf"/></g>` +
      `<path d="M128 26 Q112 34 111 104" stroke="#8cc4cf" stroke-width="7" fill="none" stroke-linecap="round"/>` +
      `<path d="M84 66 h54 l-6 62 q-21 6 -42 0z" fill="${W}" fill-opacity=".75" stroke="#4f8791" stroke-width="3"/><path d="M87 84 h48 l-4 42 q-20 5 -40 0z" fill="#8cc4cf" opacity=".8"/>` +
      `<circle cx="306" cy="64" r="32" fill="${G}"/><circle cx="306" cy="64" r="25" fill="#f7e39a"/>` + [0, 45, 90, 135].map(a => `<path d="M306 40 V88" stroke="${G}" stroke-width="3" transform="rotate(${a} 306 64)"/>`).join("") +
      `<path d="M342 110 q18 -22 34 -4 q-12 20 -34 4z" fill="${O2}"/><path d="M262 114 q-16 -14 -26 2 q14 12 26 -2z" fill="${O2}"/>`),
    // S5 Present, open and serve wine: the corkscrew and the cork.
    s5: wrap("#3f1a22",
      `<path d="M70 44 Q126 22 196 38 L236 46 Q244 54 234 60 L190 58 Q126 50 78 64 Q62 58 70 44z" fill="${T}"/><circle cx="216" cy="50" r="5" fill="${CREAM}"/>` +
      `<path d="M216 52 l36 26 l-6 14 l-36 -26z" fill="#c9ccd1"/><path d="M246 84 l10 12" stroke="#c9ccd1" stroke-width="6" stroke-linecap="round"/>` +
      `<path d="M138 50 v8 q18 6 0 14 q-18 8 0 14 q18 6 0 14 q-18 8 0 14 q10 4 2 16" stroke="#d9dce0" stroke-width="6" fill="none" stroke-linecap="round"/>` +
      `<g transform="rotate(-14 316 100)"><rect x="290" y="62" width="50" height="74" rx="6" fill="#d8b384"/><ellipse cx="315" cy="64" rx="25" ry="8" fill="#e8cba2"/><path d="M292 112 h46 v18 q0 6 -6 6 h-34 q-6 0 -6 -6z" fill="#8c2f3f"/><path d="M302 80 h10 M318 92 h12 M300 100 h8" stroke="#a9814f" stroke-width="3" stroke-linecap="round"/></g>`),
    // S6 Prepare the table and serve the plates: a silver cloche on a folded napkin.
    s6: wrap("#e3e1ec",
      `<path d="M0 116 H400 V150 H0z" fill="${W}"/><path d="M0 116 h400" stroke="#b9b3cf" stroke-width="3"/><path d="M40 150 l20 -34 M150 150 l6 -34 M250 150 l-6 -34 M360 150 l-20 -34" stroke="#d5d1e2" stroke-width="3"/>` +
      `<ellipse cx="200" cy="112" rx="108" ry="12" fill="#c3c6cf"/><path d="M108 106 a92 78 0 0 1 184 0z" fill="#aeb3bf"/><path d="M130 98 a76 64 0 0 1 62 -56" stroke="${W}" stroke-width="7" fill="none" stroke-linecap="round" opacity=".8"/><circle cx="200" cy="24" r="9" fill="#8b909d"/>` +
      `<path d="M48 70 q-8 -10 0 -20 q8 -10 0 -20 M352 70 q-8 -10 0 -20 q8 -10 0 -20" stroke="${T}" stroke-width="4" fill="none" stroke-linecap="round" opacity=".5"/>`),
    // S7 Read the room: the kitchen pass with its lamps, a ready dish and the clock.
    s7: wrap("#f7dfb8",
      `<rect x="28" y="18" width="242" height="92" rx="4" fill="#5a4632"/><rect x="36" y="26" width="226" height="84" fill="#fbeecf"/>` +
      [86, 149, 212].map(x => `<path d="M${x} 26 v12" stroke="${INK}" stroke-width="3"/><path d="M${x - 18} 54 q0 -16 18 -16 q18 0 18 16z" fill="${T}"/><path d="M${x - 16} 56 l-10 44 h52 l-10 -44z" fill="${G}" opacity=".35"/>`).join("") +
      `<rect x="18" y="108" width="262" height="12" rx="3" fill="#8a5a36"/><rect x="0" y="134" width="400" height="16" fill="${O}"/>` +
      `<path d="M62 100 h48 q-6 9 -24 9 q-18 0 -24 -9z" fill="${W}" stroke="${O}" stroke-width="2"/><path d="M188 100 h48 q-6 9 -24 9 q-18 0 -24 -9z" fill="${W}" stroke="${O}" stroke-width="2"/><path d="M72 99 q14 -14 28 0z" fill="${O2}"/><path d="M198 99 q14 -14 28 0z" fill="${T}"/>` +
      `<circle cx="336" cy="62" r="38" fill="${W}" stroke="${INK}" stroke-width="5"/>` + [0, 90, 180, 270].map(a => `<path d="M336 30 v7" stroke="${INK}" stroke-width="4" transform="rotate(${a} 336 62)"/>`).join("") +
      `<path d="M336 62 V42 M336 62 l15 9" stroke="${T}" stroke-width="5" stroke-linecap="round"/>`),
    // S8 Arrivederci: Rome at night, the dome, the moon and a scooter heading home.
    s8: wrap("#28384f",
      `<circle cx="330" cy="36" r="20" fill="#f4e7b5"/><circle cx="339" cy="30" r="17" fill="#28384f"/>` + [[40, 24], [92, 44], [150, 18], [250, 28], [380, 70], [284, 62]].map(([x, y]) => `<circle cx="${x}" cy="${y}" r="2.2" fill="#f4e7b5"/>`).join("") +
      `<path d="M0 124 V96 h34 V84 h30 v12 h26 V124z M250 124 V92 h40 v-10 h36 v14 h74 V124z" fill="#1c2940"/>` +
      `<path d="M104 124 V92 h22 a36 40 0 0 1 72 0 h22 V124z" fill="#b8a57d"/><rect x="154" y="38" width="16" height="16" fill="#b8a57d"/><path d="M162 22 v18 M156 28 h12" stroke="#b8a57d" stroke-width="3"/>` + [116, 138, 160, 182, 204].map(x => `<path d="M${x} 122 v-14 a5 5 0 0 1 10 0 v14z" fill="#28384f" transform="translate(-5 0)"/>`).join("") +
      `<rect x="0" y="124" width="400" height="26" fill="#121b2b"/>` +
      `<g transform="translate(268,78)"><circle cx="14" cy="50" r="12" fill="${INK}" stroke="${W}" stroke-width="3"/><circle cx="82" cy="50" r="12" fill="${INK}" stroke="${W}" stroke-width="3"/><path d="M2 46 q2 -24 28 -24 h16 l6 22 h12 l10 -42 l8 4 l-4 18 q8 8 6 26 l-14 2 H30 q-2 -12 -16 -12 q-8 0 -12 6z" fill="${T}"/><path d="M8 18 h38" stroke="${CREAM}" stroke-width="7" stroke-linecap="round"/><path d="M68 0 h16" stroke="${W}" stroke-width="4" stroke-linecap="round"/><path d="M92 14 l34 -8 v24z" fill="${G}" opacity=".45"/></g>`),
    // Hands, glasses and the table: a tray carried on an open hand, glasses held low, the table edge below.
    m13: wrap("#edf1e7",
      `<circle cx="64" cy="38" r="16" fill="${G}" opacity=".55"/>` +
      `<rect x="0" y="112" width="400" height="10" fill="${W}" opacity=".85"/><rect x="0" y="122" width="400" height="28" fill="${O}"/>` +
      `<path d="M70 112 v-16 M64 96 v6 M76 96 v6 M70 96 v6" stroke="${O}" stroke-width="3" stroke-linecap="round"/><path d="M92 112 v-22 q6 4 0 12" stroke="${O}" stroke-width="3" fill="none" stroke-linecap="round"/>` +
      `<path d="M168 30 h28 q0 24 -14 28 q-14 -4 -14 -28z" fill="${W}" stroke="${INK}" stroke-width="2"/><path d="M182 58 v12 M172 71 h20" stroke="${INK}" stroke-width="3" stroke-linecap="round"/>` +
      `<rect x="208" y="40" width="20" height="31" rx="3" fill="${SKY}" stroke="${INK}" stroke-width="2"/><path d="M210 52 h16" stroke="${W}" stroke-width="3"/>` +
      `<path d="M240 30 h28 q0 24 -14 28 q-14 -4 -14 -28z" fill="${W}" stroke="${INK}" stroke-width="2"/><path d="M242 42 h24 q-2 14 -12 16 q-10 -2 -12 -16z" fill="#7a1f2b"/><path d="M254 58 v12 M244 71 h20" stroke="${INK}" stroke-width="3" stroke-linecap="round"/>` +
      `<g transform="translate(-6,-14)"><path d="M400 150 L400 104 Q352 96 300 98 L286 104 Q332 112 400 150z" fill="${O}"/>` +
      `<path d="M292 96 h-8 v12 h10z" fill="${W}" stroke="${O}" stroke-width="2"/>` +
      `<path d="M286 98 q-24 -6 -54 -4 q-22 2 -30 8 q14 8 40 8 q30 0 44 -6z" fill="${CREAM}" stroke="${O}" stroke-width="2.5"/>` +
      `<path d="M212 102 q8 4 20 4 M222 98 q8 4 22 4" stroke="${O}" stroke-width="2" fill="none" stroke-linecap="round" opacity=".6"/></g>` +
      `<ellipse cx="218" cy="78" rx="84" ry="10" fill="#d6dcc6" stroke="${O}" stroke-width="3"/>`),

    // Following through and concluding: the check presenter, a pen, and coffee to close the meal.
    m14: wrap("#f3eee2",
      `<circle cx="352" cy="36" r="18" fill="${G}" opacity=".45"/>` +
      `<rect x="0" y="122" width="400" height="28" fill="${O}"/>` +
      `<rect x="104" y="50" width="124" height="72" rx="7" fill="${O}"/><rect x="118" y="34" width="78" height="80" rx="3" fill="${W}" stroke="${O2}" stroke-width="2"/>` +
      `<path d="M130 50 h54 M130 62 h40 M130 74 h48 M130 86 h30" stroke="${O2}" stroke-width="3" stroke-linecap="round"/><path d="M130 100 h22 M162 100 h22" stroke="${INK}" stroke-width="3" stroke-linecap="round"/>` +
      `<path d="M206 44 l42 50" stroke="${G}" stroke-width="8" stroke-linecap="round"/><path d="M248 94 l4 6" stroke="${INK}" stroke-width="4" stroke-linecap="round"/>` +
      `<ellipse cx="300" cy="120" rx="46" ry="8" fill="${W}" stroke="${O2}" stroke-width="2.5"/>` +
      `<path d="M272 82 h56 v14 q0 22 -28 22 q-28 0 -28 -22z" fill="${W}" stroke="${O}" stroke-width="3"/><path d="M328 90 q16 0 14 12 q-2 10 -16 8" stroke="${O}" stroke-width="3" fill="none"/>` +
      `<path d="M288 74 q-8 -10 0 -20 q8 -10 0 -20 M308 74 q-8 -10 0 -20 q8 -10 0 -20" stroke="${O2}" stroke-width="2.5" fill="none" stroke-linecap="round" opacity=".7"/>`),
    // Practice, shadowing and transfer: the trainee following the lead's steps, a star for the hand-over.
    m16: wrap("#e9efe6",
      `<rect x="0" y="118" width="400" height="32" fill="${O}"/>` +
      [[96, 130], [128, 138], [160, 130], [192, 138], [224, 130]].map(([x, y]) => `<ellipse cx="${x}" cy="${y}" rx="7" ry="4" fill="${CREAM}" opacity=".85"/>`).join("") +
      `<circle cx="258" cy="50" r="19" fill="${O2}"/><path d="M228 118 q30 -72 60 0z" fill="${O2}"/>` +
      `<path d="M286 86 l30 -16" stroke="${O2}" stroke-width="7" stroke-linecap="round"/>` +
      `<circle cx="170" cy="66" r="14" fill="${T}"/><path d="M148 118 q22 -54 44 0z" fill="${T}"/>` +
      `<path d="M330 40 l6 12 l13 2 l-9 9 l2 13 l-12 -6 l-12 6 l2 -13 l-9 -9 l13 -2z" fill="${G}"/>` +
      `<path d="M196 90 q20 -12 34 -4" stroke="${INK}" stroke-width="3" fill="none" stroke-dasharray="4 6" stroke-linecap="round" opacity=".5"/>`),
    m1: wrap(SKY,
      `<circle cx="310" cy="58" r="34" fill="${G}" opacity=".85"/>` +
      `<path d="M0 118 Q120 96 220 112 T400 104 V150 H0z" fill="${O2}" opacity=".5"/>` +
      `<path d="M95 120 V62 Q170 40 250 50 L262 64 V120z" fill="${CREAM}"/>` +
      `<path d="M250 50 L262 64 V120 H236 V70z" fill="#e6dcc1"/>` +
      arches(104, 66, 6, 24, 22, O) + arches(104, 92, 6, 24, 26, O) +
      `<rect x="0" y="120" width="400" height="30" fill="${O}"/>`),
    m2: wrap("#e7efe4",
      `<circle cx="70" cy="40" r="10" fill="${G}" opacity=".6"/><circle cx="340" cy="112" r="14" fill="${O2}" opacity=".35"/>` +
      `<path d="M200 22 L252 40 V78 Q252 112 200 130 Q148 112 148 78 V40z" fill="${O}"/>` +
      `<path d="M200 34 L240 48 V78 Q240 104 200 118z" fill="${O2}"/>` +
      `<path d="M178 76 l16 16 l30 -32" fill="none" stroke="${W}" stroke-width="10" stroke-linecap="round" stroke-linejoin="round"/>` +
      `<path d="M300 40 q18 -14 30 6 q-20 10 -30 -6z" fill="${O2}"/><path d="M90 104 q-18 -12 -30 6 q20 10 30 -6z" fill="${O2}"/>`),
    m3: wrap("#f4ead6",
      `<rect x="0" y="108" width="400" height="42" fill="${T}" opacity=".9"/>` +
      `<path d="M0 108 h400" stroke="${CREAM}" stroke-width="3" stroke-dasharray="14 10"/>` +
      `<ellipse cx="160" cy="98" rx="74" ry="16" fill="${W}"/><path d="M90 96 Q160 150 230 96z" fill="${W}"/>` +
      `<path d="M112 92 q14 -20 30 -4 q12 -22 30 -2 q14 -18 28 0" fill="none" stroke="${G}" stroke-width="7" stroke-linecap="round"/>` +
      `<circle cx="138" cy="86" r="6" fill="${T}"/><circle cx="176" cy="84" r="5" fill="${T}"/><path d="M150 80 q6 -8 12 0" stroke="${O}" stroke-width="4" fill="none"/>` +
      `<path d="M286 40 h36 q0 34 -18 40 q-18 -6 -18 -40z" fill="#7a1f2b"/><path d="M286 40 h36" stroke="${INK}" stroke-width="2"/>` +
      `<path d="M304 80 v26 M290 108 h28" stroke="${INK}" stroke-width="4" stroke-linecap="round"/>`),
    m4: wrap("#e9ede0",
      `<rect x="0" y="0" width="400" height="20" fill="${O}" opacity=".25"/>` +
      `<ellipse cx="200" cy="104" rx="130" ry="26" fill="${W}" stroke="${O2}" stroke-width="3"/>` +
      `<circle cx="140" cy="100" r="13" fill="${CREAM}" stroke="${O}" stroke-width="3"/><circle cx="200" cy="108" r="13" fill="${CREAM}" stroke="${O}" stroke-width="3"/><circle cx="260" cy="100" r="13" fill="${CREAM}" stroke="${O}" stroke-width="3"/>` +
      `<path d="M200 30 q10 14 0 28 q-10 -14 0 -28z" fill="${G}"/><rect x="195" y="56" width="10" height="34" fill="${W}" stroke="${O}" stroke-width="2"/>` +
      `<circle cx="60" cy="62" r="14" fill="${O}"/><path d="M40 118 q20 -46 40 0z" fill="${O}"/>` +
      `<circle cx="340" cy="62" r="14" fill="${T}"/><path d="M320 118 q20 -46 40 0z" fill="${T}"/>`),
    m5: wrap("#f6e7e1",
      `<circle cx="330" cy="40" r="22" fill="${G}" opacity=".5"/>` +
      `<rect x="96" y="30" width="150" height="70" rx="16" fill="${W}" stroke="${T}" stroke-width="3"/><path d="M130 100 l-6 24 l26 -24z" fill="${W}" stroke="${T}" stroke-width="3" stroke-linejoin="round"/>` +
      `<text x="171" y="78" font-family="Georgia,serif" font-size="34" fill="${T}" text-anchor="middle">A A A</text>` +
      `<path d="M262 120 q30 -30 60 0z" fill="${O}"/><path d="M276 108 l10 -40 l10 40" fill="none" stroke="${O}" stroke-width="4"/>` +
      `<rect x="0" y="126" width="400" height="24" fill="${O}" opacity=".85"/>`),
    m6: wrap("#e6ecdf",
      `<rect x="0" y="118" width="400" height="32" fill="${O}"/>` +
      [[110, O2], [170, T], [230, O], [290, G]].map(([x, c]) =>
        `<circle cx="${x}" cy="66" r="16" fill="${c}"/><path d="M${x - 24} 118 q24 -58 48 0z" fill="${c}"/>`).join("") +
      `<path d="M126 86 h28 M186 86 h28 M246 86 h28" stroke="${INK}" stroke-width="4" stroke-linecap="round" opacity=".5"/>`),
    // The welcome: an open arched door with warm light, and the podium.
    m7: wrap("#efe9da",
      `<rect x="0" y="122" width="400" height="28" fill="${O}"/>` +
      `<path d="M120 122 V62 a50 50 0 0 1 100 0 V122z" fill="${CREAM}" stroke="${O}" stroke-width="4"/>` +
      `<path d="M134 122 V64 a36 36 0 0 1 72 0 V122z" fill="${G}" opacity=".55"/>` +
      `<path d="M206 122 V64 L232 74 V128z" fill="${O2}"/>` +
      `<rect x="268" y="74" width="46" height="48" rx="3" fill="${O}"/><rect x="262" y="66" width="58" height="10" rx="3" fill="${INK}" opacity=".8"/>` +
      `<rect x="280" y="84" width="22" height="28" rx="2" fill="${W}"/><path d="M285 92 h12 M285 98 h12 M285 104 h8" stroke="${O2}" stroke-width="2"/>` +
      `<circle cx="70" cy="44" r="12" fill="${T}" opacity=".6"/><circle cx="356" cy="36" r="8" fill="${G}" opacity=".7"/>`),
    // Our menu: a pizza on a board and a plate of pasta.
    m8: wrap("#f4ead6",
      `<rect x="0" y="116" width="400" height="34" fill="${O}" opacity=".9"/>` +
      `<rect x="70" y="88" width="160" height="22" rx="11" fill="#c9a06a"/><rect x="226" y="94" width="34" height="10" rx="5" fill="#c9a06a"/>` +
      `<ellipse cx="150" cy="86" rx="70" ry="22" fill="#e9c37a"/><ellipse cx="150" cy="84" rx="58" ry="16" fill="${T}"/>` +
      `<circle cx="126" cy="82" r="6" fill="${W}"/><circle cx="160" cy="88" r="6" fill="${W}"/><circle cx="176" cy="78" r="5" fill="${W}"/><circle cx="140" cy="76" r="5" fill="${W}"/>` +
      `<path d="M118 90 q4 -6 8 0 M168 74 q4 -6 8 0 M150 80 q4 -6 8 0" stroke="${O}" stroke-width="3" fill="none"/>` +
      `<ellipse cx="300" cy="100" rx="56" ry="13" fill="${W}"/><path d="M246 98 Q300 140 354 98z" fill="${W}"/>` +
      `<path d="M266 96 q10 -18 22 -4 q10 -18 22 -2 q10 -16 22 0" fill="none" stroke="${G}" stroke-width="6" stroke-linecap="round"/>` +
      `<path d="M300 40 l4 30 M312 40 l-2 30" stroke="${INK}" stroke-width="3" stroke-linecap="round" opacity=".6"/>`),
    // Guest questions: a question bubble and a wedge of cheese.
    m9: wrap("#e8eee2",
      `<rect x="0" y="124" width="400" height="26" fill="${O}"/>` +
      `<rect x="80" y="26" width="120" height="72" rx="18" fill="${W}" stroke="${O}" stroke-width="3"/><path d="M112 98 l-8 22 l26 -22z" fill="${W}" stroke="${O}" stroke-width="3" stroke-linejoin="round"/>` +
      `<text x="140" y="80" font-family="Georgia,serif" font-size="50" fill="${O}" text-anchor="middle">?</text>` +
      `<path d="M240 122 L330 122 L330 84 L240 104z" fill="${G}"/><path d="M240 104 L330 84 L312 72 z" fill="#f0cf6a"/>` +
      `<circle cx="270" cy="108" r="5" fill="#c99a22"/><circle cx="300" cy="104" r="7" fill="#c99a22"/><circle cx="316" cy="114" r="4" fill="#c99a22"/>` +
      `<circle cx="350" cy="44" r="12" fill="${T}" opacity=".5"/>`),
    // Italian wine: a bottle, a glass and a bunch of grapes.
    m10: wrap("#f1e6e4",
      `<rect x="0" y="122" width="400" height="28" fill="${O}"/>` +
      `<path d="M150 24 h20 v24 q16 12 16 30 v44 h-52 v-44 q0 -18 16 -30z" fill="#5a1a26"/><rect x="148" y="18" width="24" height="10" rx="2" fill="${T}"/>` +
      `<rect x="138" y="80" width="44" height="26" rx="3" fill="${CREAM}"/><path d="M146 90 h28 M146 97 h20" stroke="${O}" stroke-width="2"/>` +
      `<path d="M214 56 h40 q0 34 -20 40 q-20 -6 -20 -40z" fill="#7a1f2b" opacity=".9"/><path d="M214 56 h40" stroke="${INK}" stroke-width="2"/>` +
      `<path d="M234 96 v20 M220 120 h28" stroke="${INK}" stroke-width="4" stroke-linecap="round"/>` +
      [[300, 60], [318, 60], [336, 60], [309, 76], [327, 76], [318, 92]].map(([x, y]) => `<circle cx="${x}" cy="${y}" r="9" fill="${O2}"/>`).join("") +
      `<path d="M318 50 q4 -14 16 -18" stroke="${O}" stroke-width="3" fill="none"/><path d="M330 34 q14 -6 22 4 q-14 8 -22 -4z" fill="${O}"/>`),
    // Taking the order: an order pad with a pencil, and a ticket.
    m11: wrap("#e9ede0",
      `<rect x="0" y="126" width="400" height="24" fill="${O}"/>` +
      `<rect x="120" y="22" width="96" height="112" rx="6" fill="${W}" stroke="${O}" stroke-width="3"/><rect x="120" y="22" width="96" height="16" rx="4" fill="${O}"/>` +
      [52, 68, 84, 100, 116].map((y, i) => `<text x="132" y="${y + 4}" font-family="Arial" font-size="11" font-weight="700" fill="${T}">${i + 1}</text><path d="M146 ${y} h56" stroke="${O2}" stroke-width="3" stroke-linecap="round" opacity=".6"/>`).join("") +
      `<path d="M236 112 l52 -76 l12 8 l-52 76 l-16 6z" fill="${G}"/><path d="M288 36 l12 8 l6 -9 l-12 -8z" fill="${T}"/>` +
      `<rect x="300" y="58" width="56" height="70" fill="${CREAM}" stroke="${O}" stroke-width="2"/><path d="M308 72 h40 M308 82 h30 M308 92 h40 M308 102 h24" stroke="${O}" stroke-width="2"/>`),
    // Serving the table: a place setting, glasses above the plate on the right.
    m12: wrap("#eef0e6",
      `<rect x="0" y="118" width="400" height="32" fill="${O}" opacity=".85"/>` +
      `<ellipse cx="200" cy="96" rx="58" ry="20" fill="${W}" stroke="${O2}" stroke-width="3"/><ellipse cx="200" cy="96" rx="36" ry="12" fill="none" stroke="${O2}" stroke-width="2" opacity=".6"/>` +
      `<path d="M120 76 v40 M114 76 v12 q6 6 12 0 v-12" stroke="${INK}" stroke-width="3" stroke-linecap="round" fill="none" opacity=".7"/>` +
      `<path d="M280 76 v40" stroke="${INK}" stroke-width="3" stroke-linecap="round" opacity=".7"/><path d="M280 76 q8 10 0 22" fill="${INK}" opacity=".5"/>` +
      `<path d="M238 30 h24 q0 22 -12 26 q-12 -4 -12 -26z" fill="#dfe8f0" stroke="${O}" stroke-width="2"/><path d="M250 56 v14 M242 72 h16" stroke="${O}" stroke-width="2"/>` +
      `<path d="M270 34 h26 q0 24 -13 28 q-13 -4 -13 -28z" fill="#7a1f2b" opacity=".85"/><path d="M283 62 v12 M274 76 h18" stroke="${INK}" stroke-width="2"/>` +
      `<circle cx="60" cy="40" r="12" fill="${G}" opacity=".7"/>`),
  };
})();
