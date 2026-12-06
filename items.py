"""Initial item catalogue; balances and ownership are persisted separately."""
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class Item:
    key: str
    name: str
    rarity: str
    base_price: int
    stackable: bool = True

CATALOGUE = {
    "ember": Item("ember", "Ember", "common", 50),
    "ashflower": Item("ashflower", "Ashflower", "uncommon", 150),
    "nocturne": Item("nocturne", "Nocturne", "rare", 500),
    "eclipse": Item("eclipse", "Eclipse", "epic", 1500, False),
    "solstice": Item("solstice", "Solstice", "legendary", 5000, False),
    "coal": Item("coal", "Coal", "common", 20),
    "copper_ore": Item("copper_ore", "Copper Ore", "common", 35),
    "iron_ore": Item("iron_ore", "Iron Ore", "uncommon", 60),
    "gold_ore": Item("gold_ore", "Gold Ore", "rare", 180),
    "diamond": Item("diamond", "Diamond", "epic", 600),
}

def get_item(key: str) -> Item:
    try:
        return CATALOGUE[key.lower()]
    except KeyError as exc:
        raise ValueError("Unknown item") from exc
