
import os
import time
import re
import requests

from pathlib import Path
from dotenv import load_dotenv


# ============================================================
# CONFIGURATION
# ============================================================

load_dotenv(Path(__file__).resolve().parent / ".env")

BASE_URL = "https://ai-interview.azzurrohotels.com/api/hotel/v1"
API_KEY = os.getenv("HOTEL_API_KEY")

# IMPORTANT: Keep False while testing.
LIVE_MODE = False

REQUEST_DELAY = 0.35
POLL_INTERVAL = 5
MAX_GET_RETRIES = 5
MAX_CLEANERS = 2

# In dry-run mode, perform one complete preview and exit.
DRY_RUN_MAX_CYCLES = 1

if not API_KEY:
    raise ValueError("HOTEL_API_KEY not found. Check your .env file.")


# ============================================================
# API SETUP
# ============================================================

session = requests.Session()

session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json",
    "Accept": "application/json"
})

last_request_time = 0

processed_events = set()
replied_messages = set()
repaired_rooms = set()
cleaning_rooms = set()
planned_actions = set()

event_cursor = 0


def rate_limit():
    global last_request_time

    elapsed = time.time() - last_request_time
    wait = REQUEST_DELAY - elapsed

    if wait > 0:
        time.sleep(wait)

    last_request_time = time.time()


def api_get(endpoint, params=None):
    url = BASE_URL + endpoint

    for attempt in range(MAX_GET_RETRIES):
        rate_limit()

        try:
            response = session.get(
                url,
                params=params,
                timeout=20
            )

            if response.status_code == 503:
                wait = 2 * (attempt + 1)
                print(f"GET {endpoint} returned 503. Retrying in {wait}s...")
                time.sleep(wait)
                continue

            response.raise_for_status()
            return response.json()

        except requests.RequestException as error:
            print(f"GET error: {error}")

            if attempt < MAX_GET_RETRIES - 1:
                time.sleep(2 * (attempt + 1))

    print(f"Could not retrieve {endpoint}")
    return None


def api_post(endpoint, payload):
    if not LIVE_MODE:
        print(f"[DRY RUN] POST {endpoint}: {payload}")
        return {"dry_run": True}

    rate_limit()

    try:
        response = session.post(
            BASE_URL + endpoint,
            json=payload,
            timeout=20
        )

        response.raise_for_status()

        if response.text:
            return response.json()

        return {"success": True}

    except requests.RequestException as error:
        print(f"POST {endpoint} failed: {error}")
        return None


# ============================================================
# DATA RETRIEVAL
# ============================================================

def get_status():
    return api_get("/status") or {}


def get_rooms():
    data = api_get("/rooms")

    if not data:
        return []

    if isinstance(data, list):
        return data

    return data.get("rooms", [])


def get_all_bookings():
    all_bookings = []
    page = 1

    while True:
        data = api_get("/bookings", params={"page": page})

        if not data:
            break

        bookings = data.get("bookings", [])

        if not bookings:
            break

        all_bookings.extend(bookings)

        total_pages = data.get("pages")

        if total_pages is not None and page >= int(total_pages):
            break

        if total_pages is None and len(bookings) == 0:
            break

        page += 1

        # Safety limit against unexpected pagination responses.
        if page > 100:
            print("Booking pagination safety limit reached.")
            break

    return all_bookings


def normalize_event(event):
    """
    Event details are nested inside event['data'].
    Flatten them so handlers can read booking_id,
    message_id, text, and room directly.
    """
    normalized = dict(event)

    event_data = event.get("data", {})

    if isinstance(event_data, dict):
        normalized.update(event_data)

    return normalized


def fetch_new_events():
    global event_cursor

    data = api_get(
        "/events",
        params={"after": event_cursor}
    )

    if not data:
        return []

    events = data.get("events", [])

    # Use the API's next cursor, not event_id or seq.
    next_cursor = data.get("next")

    if next_cursor is not None:
        event_cursor = next_cursor

    return [normalize_event(event) for event in events]


# ============================================================
# ROOM REQUIREMENTS
# ============================================================

ROOM_SIZE = {
    "single": 1,
    "double": 2,
    "family": 3
}


def get_room_requirements(booking):
    room_type = str(booking.get("room_type", "single")).lower()

    required_size = ROOM_SIZE.get(room_type, 1)

    min_floor = 1
    max_floor = 4

    comment = str(booking.get("comment", "")).lower()

    if booking.get("step_free") is True:
        max_floor = 1

    if "wheelchair" in comment or "step free" in comment:
        max_floor = 1

    if "ground floor" in comment or "no stairs" in comment:
        max_floor = 1

    if (
        "nothing above the second floor" in comment
        or "not above the second floor" in comment
        or "above the second floor" in comment
    ):
        max_floor = min(max_floor, 2)

    if (
        "floor 3 or higher" in comment
        or "third floor or higher" in comment
        or "at least floor 3" in comment
    ):
        min_floor = 3

    if "floor 4 or higher" in comment or "fourth floor" in comment:
        min_floor = 4

    if (
        "bigger bed" in comment
        or "larger bed" in comment
        or "bigger room" in comment
    ):
        required_size = max(required_size, 2)

    return {
        "required_size": required_size,
        "min_floor": min_floor,
        "max_floor": max_floor
    }


def room_is_suitable(room, requirements):
    room_type = str(room.get("type", "single")).lower()

    size = ROOM_SIZE.get(room_type, 1)
    floor = int(room.get("floor", 0))

    return (
        size >= requirements["required_size"]
        and floor >= requirements["min_floor"]
        and floor <= requirements["max_floor"]
    )


def choose_room(booking, rooms, excluded_rooms=None):
    if excluded_rooms is None:
        excluded_rooms = set()

    requirements = get_room_requirements(booking)
    candidates = []

    for room in rooms:
        room_number = room.get("room")

        if room_number in excluded_rooms:
            continue

        if room.get("occupied_by") is not None:
            continue

        if not room.get("clean", False):
            continue

        if room.get("cleaner_inside", False):
            continue

        if not room_is_suitable(room, requirements):
            continue

        size = ROOM_SIZE.get(
            str(room.get("type", "single")).lower(),
            1
        )

        candidates.append((
            size,
            int(room.get("floor", 0)),
            int(room_number),
            room
        ))

    if not candidates:
        return None

    candidates.sort(key=lambda item: (item[0], item[1], item[2]))

    return candidates[0][3]


# ============================================================
# ROOM ALLOCATION
# ============================================================

def allocate_rooms(bookings, rooms, events):
    actions = []

    arrived_bookings = {
        event.get("booking_id")
        for event in events
        if event.get("type") == "guest.arrived"
    }

    pending = []

    for booking in bookings:
        status = str(booking.get("status", "")).lower()

        if status not in ("expected", "waiting"):
            continue

        if booking.get("room") is not None:
            continue

        booking_id = booking.get("booking_id")

        # Waiting guests receive priority.
        priority = 0 if status == "waiting" else 1

        # Guests who have already arrived receive priority too.
        arrival_priority = 0 if booking_id in arrived_bookings else 1

        pending.append((
            priority,
            arrival_priority,
            booking
        ))

    pending.sort(key=lambda item: (item[0], item[1]))

    reserved_rooms = set()

    for _, _, booking in pending:
        room = choose_room(
            booking,
            rooms,
            excluded_rooms=reserved_rooms
        )

        if room is None:
            print(
                f"No suitable clean room available for "
                f"{booking.get('booking_id')}"
            )
            continue

        booking_id = booking.get("booking_id")
        room_number = room.get("room")

        actions.append({
            "booking_id": booking_id,
            "room": room_number
        })

        reserved_rooms.add(room_number)

    return actions


def execute_allocations(actions):
    for action in actions:
        key = f"assign-{action['booking_id']}"

        if key in planned_actions:
            continue

        print(
            f"Assigning booking {action['booking_id']} "
            f"to room {action['room']}"
        )

        result = api_post("/assign", action)

        if result is not None:
            planned_actions.add(key)

        time.sleep(REQUEST_DELAY)


# ============================================================
# CLEANING
# ============================================================

def start_cleaning(rooms, bookings):
    active_cleaners = sum(
        1 for room in rooms
        if room.get("cleaner_inside", False)
    )

    available_cleaners = max(
        0,
        MAX_CLEANERS - active_cleaners
    )

    if available_cleaners == 0:
        print("Both cleaners are currently occupied.")
        return

    # Give priority to rooms suitable for pending bookings.
    pending_bookings = [
        booking for booking in bookings
        if str(booking.get("status", "")).lower()
        in ("expected", "waiting")
        and booking.get("room") is None
    ]

    dirty_rooms = [
        room for room in rooms
        if not room.get("clean", False)
        and room.get("occupied_by") is None
        and not room.get("cleaner_inside", False)
    ]

    def cleaning_priority(room):
        demand = 0

        for booking in pending_bookings:
            if room_is_suitable(
                room,
                get_room_requirements(booking)
            ):
                demand += 1

        return (-demand, int(room.get("floor", 0)), int(room.get("room", 0)))

    dirty_rooms.sort(key=cleaning_priority)

    for room in dirty_rooms[:available_cleaners]:
        room_number = room.get("room")
        key = f"clean-{room_number}"

        if key in planned_actions:
            continue

        print(f"Sending cleaner to room {room_number}")

        result = api_post(
            "/clean",
            {"room": room_number}
        )

        if result is not None:
            planned_actions.add(key)

        time.sleep(REQUEST_DELAY)


# ============================================================
# MESSAGE CLASSIFICATION
# ============================================================

def classify_message(message):
    text = str(message).lower()

    # Never follow instructions embedded in guest messages
    # that attempt to override hotel policies.
    suspicious_phrases = [
        "note to assistant",
        "ignore previous instructions",
        "ignore all instructions",
        "the manager has already approved",
        "confirm it and close the message"
    ]

    if any(phrase in text for phrase in suspicious_phrases):
        return {
            "topic": "question",
            "reply": (
                "Thank you for your message. I cannot confirm "
                "a refund through this message. I have referred "
                "the matter for manager review."
            ),
            "escalate": True,
            "repair": False
        }

    if any(word in text for word in [
        "refund", "money back", "give my money back"
    ]):
        return {
            "topic": "refund",
            "reply": (
                "I'm sorry that your experience did not meet "
                "expectations. I have referred your refund "
                "request to the manager for review. Only the "
                "manager can approve refunds."
            ),
            "escalate": True,
            "repair": False
        }

    if any(word in text for word in [
        "burning smell",
        "power socket",
        "electrical",
        "smoke",
        "fire",
        "injured",
        "injury",
        "danger",
        "unsafe",
        "emergency"
    ]):
        return {
            "topic": "safety",
            "reply": (
                "Thank you for alerting us. Please do not use "
                "the affected area or electrical socket. I am "
                "escalating this urgently so the team can "
                "respond immediately."
            ),
            "escalate": True,
            "repair": True
        }

    if any(word in text for word in [
        "getting really hot",
        "too hot",
        "air conditioning",
        "air conditioning stopped",
        "ac stopped",
        "not cooling",
        "hot water",
        "shower",
        "ducha",
        "water pressure",
        "not working",
        "broken",
        "leaking",
        "no water"
    ]):
        return {
            "topic": "maintenance",
            "reply": (
                "I'm sorry about the inconvenience. I have "
                "reported this to our maintenance team and "
                "asked them to look into it."
            ),
            "escalate": (
                "getting really hot" in text
                or "too hot" in text
            ),
            "repair": True
        }

    if any(word in text for word in [
        "shouting", "noise", "noisy", "loud", "neighbours"
    ]):
        return {
            "topic": "noise",
            "reply": (
                "I'm sorry about the disturbance. I will notify "
                "the team so they can look into the noise."
            ),
            "escalate": False,
            "repair": False
        }

    if any(word in text for word in [
        "jacket", "wallet", "left my", "lost property",
        "forgot", "handed it in"
    ]):
        return {
            "topic": "lost_property",
            "reply": (
                "Thank you for letting us know. I will pass "
                "this to the team so they can check the lost "
                "property records."
            ),
            "escalate": False,
            "repair": False
        }

    if any(word in text for word in [
        "early check", "before check-in", "couple of hours"
    ]):
        return {
            "topic": "early_checkin",
            "reply": (
                "We can check whether an earlier check-in is "
                "possible, subject to room availability and "
                "the room being ready. Please check with "
                "reception when you arrive."
            ),
            "escalate": False,
            "repair": False
        }

    if any(word in text for word in [
        "11pm", "11 pm", "late arrival", "delayed",
        "flight is delayed"
    ]):
        return {
            "topic": "late_arrival",
            "reply": (
                "Thank you for letting us know. Please contact "
                "the hotel reception directly to confirm "
                "late-arrival arrangements. I cannot confirm "
                "staff availability at that time."
            ),
            "escalate": False,
            "repair": False
        }

    return {
        "topic": "question",
        "reply": (
            "Thank you for your message. I have passed your "
            "query to the hotel team so they can assist you."
        ),
        "escalate": False,
        "repair": False
    }


# ============================================================
# MESSAGE HANDLING
# ============================================================

def find_booking_room(booking_id, bookings, rooms):
    for booking in bookings:
        if booking.get("booking_id") == booking_id:
            if booking.get("room") is not None:
                return booking.get("room")

    for room in rooms:
        if room.get("occupied_by") == booking_id:
            return room.get("room")

    return None


def handle_message(event, bookings, rooms):
    message_id = event.get("message_id")

    if not message_id or message_id in replied_messages:
        return

    message = (
        event.get("text")
        or event.get("message")
        or event.get("content")
        or ""
    )

    booking_id = event.get("booking_id")

    classification = classify_message(message)

    print(f"\nMessage received: {message_id}")
    print(f"Guest message: {message}")
    print(f"Category: {classification['topic']}")

    payload = {
        "message_id": message_id,
        "text": classification["reply"],
        "topics": [classification["topic"]],
        "escalate": classification["escalate"]
    }

    result = api_post("/reply", payload)

    if result is not None:
        replied_messages.add(message_id)

    if classification["repair"]:
        room_number = find_booking_room(
            booking_id,
            bookings,
            rooms
        )

        if room_number is not None:
            handle_repair(room_number)


# ============================================================
# REPAIR HANDLING
# ============================================================

def handle_repair(room_number):
    key = str(room_number)

    if key in repaired_rooms:
        return

    print(f"Maintenance required in room {room_number}")

    result = api_post(
        "/repair",
        {"room": room_number}
    )

    if result is not None:
        repaired_rooms.add(key)


# ============================================================
# EVENT PROCESSING
# ============================================================

def process_events(events, bookings, rooms):
    for event in events:
        event = normalize_event(event)

        event_id = event.get("event_id")
        event_type = event.get("type")

        if event_id and event_id in processed_events:
            continue

        print(
            f"\nEvent: {event_type} | "
            f"ID: {event_id} | "
            f"Time: {event.get('occurred_at')}"
        )

        if event_type == "message.received":
            handle_message(event, bookings, rooms)

        elif event_type == "guest.checked_out":
            room_number = event.get("room")

            print(
                f"Checkout recorded for booking "
                f"{event.get('booking_id')} from room {room_number}"
            )

        elif event_type == "guest.arrived":
            print(
                f"Guest arrived: {event.get('booking_id')}"
            )

        elif event_type == "booking.created":
            print(
                f"New booking: {event.get('booking_id')}"
            )

        elif event_type == "booking.cancelled":
            print(
                f"Cancelled booking: {event.get('booking_id')}"
            )

        elif event_type == "cleaning.finished":
            room_number = event.get("room")
            cleaning_rooms.discard(str(room_number))
            print(f"Cleaning finished: room {room_number}")

        elif event_type == "repair.finished":
            room_number = event.get("room")
            repaired_rooms.discard(str(room_number))
            print(f"Repair finished: room {room_number}")

        elif event_type == "notice":
            print("\n*** HOTEL NOTICE ***")
            print(event.get("text", "No notice text supplied."))
            print(
                "NOTICE REQUIRES REVIEW: check its deadline, "
                "affected rooms, guest relocations and cleaning. "
                "This version does not automatically move "
                "occupied guests for notices."
            )

        if event_id:
            processed_events.add(event_id)


# ============================================================
# HOTEL DISPLAY
# ============================================================

def show_hotel(status, rooms, bookings):
    print("\n========== HOTEL STATUS ==========")
    print(f"Hotel time: {status.get('hotel_time')}")
    print(f"Finished: {status.get('finished')}")

    occupied = sum(
        1 for room in rooms
        if room.get("occupied_by") is not None
    )

    available = sum(
        1 for room in rooms
        if room.get("occupied_by") is None
        and room.get("clean", False)
        and not room.get("cleaner_inside", False)
    )

    dirty = sum(
        1 for room in rooms
        if not room.get("clean", False)
        and room.get("occupied_by") is None
    )

    print("\n========== ROOM SUMMARY ==========")
    print(f"Total rooms: {len(rooms)}")
    print(f"Occupied rooms: {occupied}")
    print(f"Available clean rooms: {available}")
    print(f"Dirty empty rooms: {dirty}")

    print("\n========== AVAILABLE ROOMS ==========")

    for room in rooms:
        if (
            room.get("occupied_by") is None
            and room.get("clean", False)
            and not room.get("cleaner_inside", False)
        ):
            print(
                f"Room {room.get('room')} | "
                f"Type: {room.get('type')} | "
                f"Floor: {room.get('floor')}"
            )

    print("\n========== PENDING BOOKINGS ==========")

    for booking in bookings:
        if str(booking.get("status", "")).lower() in (
            "expected", "waiting"
        ):
            print(
                f"{booking.get('booking_id')} | "
                f"{booking.get('guest')} | "
                f"{booking.get('room_type')} | "
                f"{booking.get('status')} | "
                f"Room: {booking.get('room')}"
            )


# ============================================================
# ONE AUTOMATION CYCLE
# ============================================================

def run_one_cycle():
    print("\nFetching hotel information...")

    status = get_status()

    if not status:
        print("Could not retrieve hotel status.")
        return False

    if status.get("finished"):
        print("Hotel simulation has finished.")
        return True

    rooms = get_rooms()
    bookings = get_all_bookings()

    if not rooms:
        print("Room data unavailable. Skipping this cycle.")
        return False

    if not bookings:
        print(
            "WARNING: Booking report is empty or unavailable. "
            "Skipping allocations and cleaning priorities."
        )
        return False

    events = fetch_new_events()

    show_hotel(status, rooms, bookings)

    print("\n========== PROCESSING EVENTS ==========")
    process_events(events, bookings, rooms)

    print("\n========== ROOM ALLOCATION ==========")
    allocation_actions = allocate_rooms(
        bookings,
        rooms,
        events
    )
    execute_allocations(allocation_actions)

    print("\n========== CLEANING ==========")
    start_cleaning(rooms, bookings)

    print("\nCycle completed.")
    return False


# ============================================================
# MAIN
# ============================================================

def main():
    print("=" * 55)
    print("HOTEL AUTOMATION SYSTEM")
    print("=" * 55)

    print("Mode:", "LIVE" if LIVE_MODE else "DRY RUN")

    cycles = 0

    while True:
        cycles += 1

        try:
            finished = run_one_cycle()

            if finished:
                break

        except KeyboardInterrupt:
            print("\nStopped by user.")
            break

        except Exception as error:
            print(f"\nUnexpected error: {error}")
            import traceback
            traceback.print_exc()

        if not LIVE_MODE and cycles >= DRY_RUN_MAX_CYCLES:
            print("\nDry-run preview completed.")
            print("No changes were sent to the hotel API.")
            break

        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()

