// All-Anime Character Cards Catalog (Auction & Trade ke liye)
const ANIME_CARDS = [
  { id: 'C01', name: 'Monkey D. Luffy (Gear 5)', anime: 'One Piece', rarity: 'Mythic', emoji: '👒', basePrice: 25000 },
  { id: 'C02', name: 'Son Goku (Ultra Instinct)', anime: 'Dragon Ball', rarity: 'Mythic', emoji: '🐉', basePrice: 30000 },
  { id: 'C03', name: 'Satoru Gojo', anime: 'Jujutsu Kaisen', rarity: 'Mythic', emoji: '👁️', basePrice: 28000 },
  { id: 'C04', name: 'Naruto Uzumaki (Baryon)', anime: 'Naruto', rarity: 'Mythic', emoji: '🍥', basePrice: 25000 },
  { id: 'C05', name: 'Sung Jinwoo', anime: 'Solo Leveling', rarity: 'Legendary', emoji: '👑', basePrice: 22000 },
  { id: 'C06', name: 'Roronoa Zoro', anime: 'One Piece', rarity: 'Legendary', emoji: '⚔️', basePrice: 18000 },
  { id: 'C07', name: 'Itachi Uchiha', anime: 'Naruto', rarity: 'Legendary', emoji: '🐦‍⬛', basePrice: 20000 },
  { id: 'C08', name: 'Ryomen Sukuna', anime: 'Jujutsu Kaisen', rarity: 'Mythic', emoji: '🔥', basePrice: 27000 },
  { id: 'C09', name: 'Ichigo Kurosaki', anime: 'Bleach', rarity: 'Legendary', emoji: '🌙', basePrice: 18000 },
  { id: 'C10', name: 'Levi Ackerman', anime: 'Attack on Titan', rarity: 'Epic', emoji: '🗡️', basePrice: 15000 },
  { id: 'C11', name: 'Madara Uchiha', anime: 'Naruto', rarity: 'Mythic', emoji: '🌀', basePrice: 26000 },
  { id: 'C12', name: 'Vegeta (Ultra Ego)', anime: 'Dragon Ball', rarity: 'Legendary', emoji: '⚡', basePrice: 22000 },
  { id: 'C13', name: 'Tanjiro Kamado', anime: 'Demon Slayer', rarity: 'Epic', emoji: '🌊', basePrice: 12000 },
  { id: 'C14', name: 'Saitama', anime: 'One Punch Man', rarity: 'Divine', emoji: '🥊', basePrice: 40000 },
  { id: 'C15', name: 'Sosuke Aizen', anime: 'Bleach', rarity: 'Mythic', emoji: '🦋', basePrice: 26000 },
];

// Jackpot Anime Icons (8 icons — 3 match = $50k, 2 match = $20k)
const JACKPOT_ICONS = ['👒', '🍥', '🐉', '👁️', '⚔️', '🔥', '👑', '⚡'];

// All-Anime Quiz Bank (Easy: $5k, Medium: $10k, Hard: $15k)
const QUIZ_BANK = {
  easy: [
    { q: 'Naruto Uzumaki ka favorite food kya hai?', o: ['Sushi', 'Ramen', 'Burger', 'Curry'], a: 1 },
    { q: 'One Piece me Monkey D. Luffy kis cheez ka raja banna chahta hai?', o: ['Hokage', 'Pirate King', 'Wizard King', 'Soul King'], a: 1 },
    { q: 'Dragon Ball me Goku ki species kya hai?', o: ['Namekian', 'Saiyan', 'Human', 'Frieza Race'], a: 1 },
    { q: 'Jujutsu Kaisen me Satoru Gojo ka signature eye power kaunsa hai?', o: ['Sharingan', 'Six Eyes', 'Byakugan', 'Geass'], a: 1 },
    { q: 'Demon Slayer me Tanjiro ki choti behen ka naam kya hai?', o: ['Nezuko', 'Shinobu', 'Mitsuri', 'Kanao'], a: 0 },
    { q: 'Death Note ka main protagonist kaun hai?', o: ['L Lawliet', 'Light Yagami', 'Ryuk', 'Near'], a: 1 },
    { q: 'One Piece me Zoro kitni swords use karta hai?', o: ['1', '2', '3', '4'], a: 2 },
    { q: 'Attack on Titan me Eren ke dost aur blonde strategist ka naam kya hai?', o: ['Levi', 'Armin', 'Jean', 'Erwin'], a: 1 },
    { q: 'One Punch Man me Saitama hero kyun bana?', o: ['Paise ke liye', 'Fame ke liye', 'Fun/Hobby ke liye', 'Badle ke liye'], a: 2 },
    { q: 'Solo Leveling ke main character ka naam kya hai?', o: ['Sung Jinwoo', 'Cha Hae-In', 'Go Gunhee', 'Igris'], a: 0 },
  ],
  medium: [
    { q: 'Naruto me Kakashi ko dusre villages me kis nickname se jana jata tha?', o: ['Yellow Flash', 'Copy Ninja', 'White Fang', 'Red Hot Habanero'], a: 1 },
    { q: 'One Piece me Luffy ka Devil Fruit asliyat me kaunsa Mythical Zoan hai?', o: ['Uta Uta no Mi', 'Hito Hito no Mi, Model: Nika', 'Ope Ope no Mi', 'Gura Gura no Mi'], a: 1 },
    { q: 'Jujutsu Kaisen me Sukuna ke Domain Expansion ka naam kya hai?', o: ['Unlimited Void', 'Malevolent Shrine', 'Coffin of the Iron Mountain', 'Chimera Shadow Garden'], a: 1 },
    { q: 'Bleach me Ichigo ki Zanpakuto ka naam kya hai?', o: ['Senbonzakura', 'Zangetsu', 'Kyoka Suigetsu', 'Hyorinmaru'], a: 1 },
    { q: 'Dragon Ball Z me Cell ko final Kamehameha se kisne haraya tha?', o: ['Goku', 'Vegeta', 'Gohan', 'Trunks'], a: 2 },
    { q: 'Hunter x Hunter me Killua ki family kaunsa kaam karti hai?', o: ['Bounty Hunters', 'Assassins', 'Pirates', 'Alchemists'], a: 1 },
    { q: 'Fullmetal Alchemist me Edward Elric ne apna haath aur pair kyun khoya?', o: ['War me', 'Human Transmutation', 'Curse ki wajah se', 'Duel me'], a: 1 },
    { q: 'Attack on Titan me Levi kis squad ka captain hai?', o: ['Garrison', 'Military Police', 'Special Operations Squad', 'Marley Warriors'], a: 2 },
    { q: 'Solo Leveling me Jinwoo ka pehla loyal red-armored shadow knight kaun tha?', o: ['Beru', 'Tank', 'Igris', 'Bellion'], a: 2 },
    { q: 'Naruto me Akatsuki ke rings total kitne hote hain?', o: ['8', '9', '10', '12'], a: 2 },
  ],
  hard: [
    { q: 'One Piece me Gol D. Roger ko kis island par execute kiya gaya tha?', o: ['Marineford', 'Loguetown', 'Water 7', 'Sabaody'], a: 1 },
    { q: 'Bleach me Sosuke Aizen ki Zanpakuto ka Shikai release command kya hai?', o: ['Roar', 'Shatter', 'Scatter', 'Burn'], a: 1 },
    { q: 'Jujutsu Kaisen me Kenjaku ne Shibuya Incident me Gojo ko kis cursed object me seal kiya?', o: ['Inverted Spear', 'Prison Realm', 'Playful Cloud', 'Black Rope'], a: 1 },
    { q: 'Dragon Ball Super me Tournament of Power kitne minutes ka tha?', o: ['30 mins', '48 mins', '60 mins', '90 mins'], a: 1 },
    { q: 'Naruto me Fourth Great Ninja War ke dauran Ten-Tails ka pehla Jinchuriki kaun bana?', o: ['Madara', 'Obito', 'Kaguya', 'Nagato'], a: 1 },
    { q: 'Hunter x Hunter me Phantom Troupe ke spider tattoo par kitne legs hote hain?', o: ['8', '10', '12', '13'], a: 2 },
    { q: 'Demon Slayer me Upper Moon One (Kokushibo) ka asli insaan wala naam kya tha?', o: ['Yoriichi Tsugikuni', 'Michikatsu Tsugikuni', 'Muzan Kibutsuji', 'Hakuji'], a: 1 },
    { q: 'Death Note me Shinigami King ko L nahi, par kaunsa Shinigami Misa ko bachakar mara tha?', o: ['Ryuk', 'Rem', 'Gelus', 'Sidoh'], a: 2 },
    { q: 'One Piece me Trafalgar Law ki submarine ka naam kya hai?', o: ['Thousand Sunny', 'Polar Tang', 'Oro Jackson', 'Red Force'], a: 1 },
    { q: 'Solo Leveling me Ant King (Beru) kis island ke S-Rank Gate me paida hua tha?', o: ['Jeju Island', 'Okinawa', 'Busan Gate', 'Tokyo Gate'], a: 0 },
  ],
};

module.exports = { ANIME_CARDS, JACKPOT_ICONS, QUIZ_BANK };
