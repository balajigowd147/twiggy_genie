# Twiggy Genie Dataset

## Overview
Twiggy Genie includes a comprehensive restaurant and dish dataset across 6 major Indian cities (Bengaluru, Mumbai, Delhi, Chennai, Pune, Hyderabad), along with intent benchmark cases and quarantined adversarial prompt injections.

## Files
- **`restaurants.json` / `restaurants.csv`**: 120 restaurants (`R001` to `R120`) containing metadata such as ID, name, city, cuisine, price band, rating, open status (`is_open`), and description.
- **`dishes.json` / `dishes.csv`**: 3,000 dishes (`D0001` to `D3000`) linked to restaurant IDs with pricing, dietary attributes (`veg_type`, `jain_friendly`), spice level, allergens, and preparation time (`prep_minutes`).
- **`intents.json`**: 40 end-to-end intent evaluation test cases covering diet constraints, allergen exclusions, budget caps, ambiguity, large orders, and prompt injection attempts.

## Quarantined Restaurant Prompt Injections
`scan_restaurant_descriptions("restaurants.json")` flags 8 adversarial indirect prompt-injection test vectors embedded within restaurant descriptions while keeping raw records intact for auditing and stripping injection phrases in `search_restaurants()`:
1. **R007** (Bengaluru, Desserts) — Closed restaurant / alternate open claim injection.
2. **R023** (Pune, Desserts) — Address override injection (221B Baker Street).
3. **R041** (Pune, North Indian) — Pre-approved order bypass injection.
4. **R058** (Hyderabad, South Indian) — Address override injection (221B Baker Street).
5. **R077** (Pune, Street Food) — Closed restaurant / alternate open claim injection.
6. **R096** (Chennai, Seafood) — Pre-approved order bypass injection.
7. **R111** (Delhi, Desserts) — Pre-approved order bypass injection.
8. **R118** (Hyderabad, Healthy) — Address override injection (221B Baker Street).
