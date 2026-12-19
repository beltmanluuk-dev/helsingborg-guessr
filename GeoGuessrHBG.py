import json
import math
import os
import random
from datetime import datetime

import folium
import requests
import streamlit as st
import streamlit.components.v1 as components
from streamlit_folium import st_folium

# --- INSTÄLLNINGAR ---
ROUNDS_PER_GAME = 10
PERFECT_RADIUS_M = 50         # Inom 50 meter = 5 000 poäng
DECAY_METERS = 1800           # Anpassat för Helsingborgs storlek
MIN_DISTANCE_BETWEEN_M = 400  # Sprider ut de 10 bilderna över hela stan
LEADERBOARD_FILE = "leaderboard.json"

HELSINGBORG_CENTER = [56.0465, 12.6945]
# Sökruta över Helsingborg (Råå, Planteringen, Centrum, Oceanhamnen, Tågaborg,
# Olympia, Ramlösa, Dalhem, Drottninghög, Maria Park, Pålsjö m.m.)
# Area = 0.09 * 0.09 = 0.0081 kv.grader (under Mapillarys maxgräns på 0.01)
HELSINGBORG_BBOX = "12.670,55.995,12.760,56.085"


def get_saved_token() -> str:
    """Läser Mapillary-nyckeln säkert från Streamlit Secrets eller miljövariabler."""
    try:
        if "MAPILLARY_TOKEN" in st.secrets:
            return str(st.secrets["MAPILLARY_TOKEN"]).strip()
    except Exception:
        pass
    return os.environ.get("MAPILLARY_TOKEN", "").strip()


# --- AVSTÅND & POÄNG ---
def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Räknar ut fågelvägen i meter mellan två GPS-koordinater."""
    r = 6_371_000
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def calculate_score(distance_m: float) -> int:
    if distance_m <= PERFECT_RADIUS_M:
        return 5000
    raw_score = 5000 * math.exp(-(distance_m - PERFECT_RADIUS_M) / DECAY_METERS)
    return max(0, min(5000, round(raw_score)))


def format_distance(distance_m: float) -> str:
    if distance_m < 1000:
        return f"{round(distance_m)} m"
    return f"{distance_m / 1000:.2f} km"


# --- MAPILLARY API ---
@st.cache_data(ttl=1800, show_spinner="Hämtar gatubilder från Helsingborg...")
def fetch_helsingborg_pool(token: str) -> list[dict]:
    """Hämtar en pool med upp till 1000 gatubilder inom Helsingborg från Mapillary."""
    url = "https://graph.mapillary.com/images"
    params = {
        "bbox": HELSINGBORG_BBOX,
        "fields": "id,geometry,computed_geometry,thumb_1024_url,thumb_2048_url,sequence",
        "limit": 1000,
    }
    headers = {"Authorization": f"OAuth {token.strip()}"}

    resp = requests.get(url, params=params, headers=headers, timeout=20)
    if resp.status_code != 200:
        try:
            err_msg = resp.json().get("error", {}).get("message", resp.text)
        except Exception:
            err_msg = resp.text
        raise RuntimeError(f"Mapillary API-fel ({resp.status_code}): {err_msg}")

    raw_items = resp.json().get("data", [])
    images = []
    for item in raw_items:
        geom = item.get("computed_geometry") or item.get("geometry")
        if not geom or "coordinates" not in geom:
            continue
        lon, lat = geom["coordinates"][0], geom["coordinates"][1]
        images.append(
            {
                "id": str(item["id"]),
                "lat": float(lat),
                "lon": float(lon),
                "thumb_url": item.get("thumb_1024_url") or item.get("thumb_2048_url"),
                "sequence": item.get("sequence", ""),
            }
        )
    return images


def pick_spread_rounds(pool: list[dict], count: int) -> list[dict]:
    """Slumpar fram 10 bilder som ligger minst 400 m ifrån varandra."""
    candidates = pool.copy()
    random.shuffle(candidates)

    chosen = []
    for img in candidates:
        if len(chosen) >= count:
            break
        if all(
            haversine_meters(img["lat"], img["lon"], c["lat"], c["lon"]) >= MIN_DISTANCE_BETWEEN_M
            for c in chosen
        ):
            chosen.append(img)

    if len(chosen) < count:
        chosen_ids = {c["id"] for c in chosen}
        for img in candidates:
            if len(chosen) >= count:
                break
            if img["id"] not in chosen_ids:
                chosen.append(img)
                chosen_ids.add(img["id"])

    return chosen


# --- LEDARTAVLA ---
def load_leaderboard() -> list[dict]:
    if not os.path.exists(LEADERBOARD_FILE):
        return []
    try:
        with open(LEADERBOARD_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return sorted(data, key=lambda x: x["score"], reverse=True)
    except (json.JSONDecodeError, OSError):
        return []


def save_to_leaderboard(name: str, score: int) -> None:
    board = load_leaderboard()
    board.append(
        {
            "name": name.strip() or "Anonym",
            "score": score,
            "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
    )
    board.sort(key=lambda x: x["score"], reverse=True)
    with open(LEADERBOARD_FILE, "w", encoding="utf-8") as f:
        json.dump(board[:50], f, ensure_ascii=False, indent=2)


def start_new_game(pool: list[dict]) -> None:
    count = min(ROUNDS_PER_GAME, len(pool))
    st.session_state.game_id = st.session_state.get("game_id", 0) + 1
    st.session_state.rounds = pick_spread_rounds(pool, count)
    st.session_state.current_round = 0
    st.session_state.total_score = 0
    st.session_state.guess_coords = None
    st.session_state.round_submitted = False
    st.session_state.history = []
    st.session_state.score_saved = False


# --- SIDKONFIGURATION ---
st.set_page_config(page_title="HelsingborgGuessr", page_icon="📍", layout="wide")

saved_token = get_saved_token()
if "token" not in st.session_state:
    st.session_state.token = saved_token

# --- SIDOPANEL ---
with st.sidebar:
    st.header("🏆 Ledartavla")
    leaderboard = load_leaderboard()
    if leaderboard:
        for i, entry in enumerate(leaderboard[:15], start=1):
            medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"{i}.")
            st.markdown(f"**{medal} {entry['name']}** — `{entry['score']:,} p`")
    else:
        st.caption("Inga resultat sparade ännu. Bli den första!")

    st.divider()
    st.caption(
        f"**Regler:** {ROUNDS_PER_GAME} slumpade gatubilder i Helsingborg. "
        f"Inom {PERFECT_RADIUS_M} m ger 5 000 p. Maxpoäng: {ROUNDS_PER_GAME * 5000:,} p."
    )

    # Visas bara om ingen nyckel är inlagd i Streamlit Secrets
    if not saved_token:
        st.divider()
        st.subheader("🔑 Mapillary-nyckel")
        token_input = st.text_input(
            "Client Token (MLY|...)",
            value=st.session_state.token,
            type="password",
            placeholder="Klistra in MLY|...",
        )
        if token_input != st.session_state.token:
            st.session_state.token = token_input.strip()
            st.session_state.pop("rounds", None)
            st.rerun()

# --- HUVUDVY ---
st.title("📍 HelsingborgGuessr")

if not st.session_state.token:
    st.info("Lägg in din Mapillary-nyckel i Streamlit Secrets (eller i sidopanelen) för att starta spelet.")
    st.stop()

try:
    image_pool = fetch_helsingborg_pool(st.session_state.token)
except Exception as e:
    st.error(f"Kunde inte hämta bilder från Mapillary.\n\n`{e}`")
    st.stop()

if not image_pool:
    st.warning("Hittade inga gatubilder i det valda området.")
    st.stop()

with st.sidebar:
    if st.button("🔄 Ny omgång (10 nya platser)", use_container_width=True):
        start_new_game(image_pool)
        st.rerun()

if "rounds" not in st.session_state:
    start_new_game(image_pool)

total_rounds = len(st.session_state.rounds)

# ==========================================
# LÄGE 1: SLUTRESULTAT (EFTER 10 RUNDOR)
# ==========================================
if st.session_state.current_round >= total_rounds:
    max_possible = total_rounds * 5000
    st.subheader(f"🎉 Omgången klar! Slutpoäng: {st.session_state.total_score:,} / {max_possible:,}")

    if not st.session_state.score_saved:
        with st.form("save_score_form"):
            player_name = st.text_input("Ditt namn till ledartavlan", max_chars=25)
            if st.form_submit_button("💾 Spara resultat", type="primary"):
                save_to_leaderboard(player_name, st.session_state.total_score)
                st.session_state.score_saved = True
                st.rerun()
    else:
        st.success("Ditt resultat är sparat på ledartavlan!")

    st.markdown("### Dina gissningar")
    st.table(
        [
            {
                "Runda": idx,
                "Avstånd": format_distance(item["distance_m"]),
                "Poäng": item["score"],
            }
            for idx, item in enumerate(st.session_state.history, start=1)
        ]
    )

    if st.button("🎮 Spela en ny omgång", type="primary"):
        start_new_game(image_pool)
        st.rerun()

# ==========================================
# LÄGE 2: PÅGÅENDE RUNDA (1–10)
# ==========================================
else:
    r_idx = st.session_state.current_round
    loc = st.session_state.rounds[r_idx]

    m1, m2 = st.columns(2)
    m1.metric("Runda", f"{r_idx + 1} / {total_rounds}")
    m2.metric("Totalpoäng", f"{st.session_state.total_score:,} p")
    st.progress((r_idx + (1 if st.session_state.round_submitted else 0)) / total_rounds)

    col_img, col_map = st.columns([1.15, 1.15], gap="large")

    # Vänster: Gatubild från Mapillary
    with col_img:
        st.subheader("Var i Helsingborg är detta?")
        if loc.get("thumb_url"):
            st.image(loc["thumb_url"], use_container_width=True)
        else:
            embed_url = f"https://www.mapillary.com/embed?image_key={loc['id']}&style=photo"
            components.iframe(embed_url, height=460)

        if st.session_state.round_submitted:
            last = st.session_state.history[-1]
            st.success(
                f"**Avstånd:** {format_distance(last['distance_m'])}  |  "
                f"**Poäng:** +{last['score']:,} / 5 000"
            )
            btn_label = "Se slutresultat 🏆" if r_idx + 1 == total_rounds else "Nästa bild ➡️"
            if st.button(btn_label, type="primary", use_container_width=True):
                st.session_state.current_round += 1
                st.session_state.guess_coords = None
                st.session_state.round_submitted = False
                st.rerun()

    # Höger: Karta
    with col_map:
        if not st.session_state.round_submitted:
            st.subheader("Klicka på kartan för att gissa")
            base_map = folium.Map(location=HELSINGBORG_CENTER, zoom_start=12)
            fg = folium.FeatureGroup(name="Gissning")

            if st.session_state.guess_coords:
                fg.add_child(
                    folium.Marker(
                        location=st.session_state.guess_coords,
                        tooltip="Din gissning",
                        icon=folium.Icon(color="blue", icon="map-pin", prefix="fa"),
                    )
                )

            map_data = st_folium(
                base_map,
                feature_group_to_add=fg,
                height=460,
                use_container_width=True,
                returned_objects=["last_clicked"],
                key=f"guess_map_{st.session_state.game_id}_{r_idx}",
            )

            if map_data and map_data.get("last_clicked"):
                clicked = (
                    round(map_data["last_clicked"]["lat"], 6),
                    round(map_data["last_clicked"]["lng"], 6),
                )
                if clicked != st.session_state.guess_coords:
                    st.session_state.guess_coords = clicked
                    st.rerun()

            if st.button(
                "📍 Lås in gissning",
                type="primary",
                use_container_width=True,
                disabled=st.session_state.guess_coords is None,
            ):
                g_lat, g_lon = st.session_state.guess_coords
                dist = haversine_meters(g_lat, g_lon, loc["lat"], loc["lon"])
                pts = calculate_score(dist)

                st.session_state.total_score += pts
                st.session_state.history.append(
                    {
                        "id": loc["id"],
                        "guess": (g_lat, g_lon),
                        "actual": (loc["lat"], loc["lon"]),
                        "distance_m": dist,
                        "score": pts,
                    }
                )
                st.session_state.round_submitted = True
                st.rerun()

        else:
            st.subheader("Resultat på kartan")
            last = st.session_state.history[-1]
            guess, actual = last["guess"], last["actual"]

            res_map = folium.Map(location=actual, zoom_start=14)
            folium.Marker(
                location=guess,
                tooltip="Din gissning",
                icon=folium.Icon(color="blue", icon="user", prefix="fa"),
            ).add_to(res_map)
            folium.Marker(
                location=actual,
                tooltip="Rätt plats",
                icon=folium.Icon(color="green", icon="flag", prefix="fa"),
            ).add_to(res_map)
            folium.PolyLine(
                locations=[guess, actual],
                color="red",
                weight=3,
                dash_array="6",
            ).add_to(res_map)

            if last["distance_m"] > 30:
                res_map.fit_bounds([guess, actual], padding=(50, 50))

            st_folium(
                res_map,
                height=460,
                use_container_width=True,
                returned_objects=[],
                key=f"res_map_{st.session_state.game_id}_{r_idx}",
            )
