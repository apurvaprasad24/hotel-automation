
import os
import re
import json
import time
import logging
from pathlib import Path

import requests
from dotenv import load_dotenv

# CONFIGURATION


BASE_URL = "https://ai-interview.azzurrohotels.com/api/hotel/v1"

LIVE_MODE = True

REQUEST_DELAY = 0.35
POLL_INTERVAL = 5
MAX_GET_RETRIES = 5
MAX_CLEANERS = 2
DRY_RUN_MAX_CYCLES = 1

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "hotel_state.json"

INSPECTION_ROOMS = {301, 401}

load_dotenv(BASE_DIR / ".env")

API_KEY = os.getenv("HOTEL_API_KEY")

if not API_KEY:
    raise RuntimeError("HOTEL_API_KEY not found in .env")

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json",
}

session = requests.Session()
session.headers.update(HEADERS)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)


# STATE MANAGEMENT


def load_state():
    defaults = {
        "event_cursor": 0,
        "processed_events": [],
        "replied_messages": [],
        "repaired_rooms": [],
        "cleaning_rooms": [],
        "planned_actions": [],
        "inspection_reserved": False,
    }

    if not STATE_FILE.exists():
        return defaults

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            saved = json.load(file)

        if not isinstance(saved, dict):
            raise ValueError("Saved state must be a JSON object.")

        for key, value in defaults.items():
            if key not in saved or not isinstance(saved[key], type(value)):
                saved[key] = value

        return saved

    except (json.JSONDecodeError, OSError, ValueError):
        logging.warning("Could not load saved state.")
        return defaults


state = load_state()


def save_state():
    if not LIVE_MODE:
        return

    temporary_file = STATE_FILE.with_suffix(".tmp")

    with open(temporary_file, "w", encoding="utf-8") as file:
        json.dump(state, file, indent=4)

    temporary_file.replace(STATE_FILE)


def remember(key, value):
    if not LIVE_MODE:
        return

    if value not in state[key]:
        state[key].append(value)
        save_state()


def forget(key, value):
    """Remove a completed action from persistent state."""
    if value in state.get(key, []):
        state[key].remove(value)
        save_state()



# API HELPERS


def api_get(endpoint, params=None):
    """GET with bounded retries for transient failures only."""
    url = f"{BASE_URL}{endpoint}"

    for attempt in range(MAX_GET_RETRIES):
        try:
            response = session.get(url, params=params, timeout=20)

            if response.status_code in (429, 500, 502, 503, 504):
                if attempt == MAX_GET_RETRIES - 1:
                    response.raise_for_status()

                retry_after = response.headers.get("Retry-After")
                try:
                    wait = min(float(retry_after), 15) if retry_after else min(2 ** attempt, 15)
                except (TypeError, ValueError):
                    wait = min(2 ** attempt, 15)

                logging.warning(
                    "GET %s returned HTTP %s. Retrying in %.1f seconds.",
                    endpoint,
                    response.status_code,
                    wait,
                )
                time.sleep(wait)
                continue

            
            response.raise_for_status()
            payload = response.json()
            time.sleep(REQUEST_DELAY)
            return payload

        except requests.HTTPError as error:
            raise RuntimeError(f"GET {endpoint} failed: {error}") from error

        except (requests.ConnectionError, requests.Timeout) as error:
            if attempt == MAX_GET_RETRIES - 1:
                raise RuntimeError(f"GET {endpoint} failed after retries: {error}") from error

            wait = min(2 ** attempt, 15)
            logging.warning("Transient GET failure for %s: %s. Retrying in %s seconds.", endpoint, error, wait)
            time.sleep(wait)

        except requests.RequestException as error:
            raise RuntimeError(f"GET {endpoint} failed: {error}") from error

    raise RuntimeError(f"Unable to fetch {endpoint}")


def api_post(endpoint, payload):
    if not LIVE_MODE:
        print(f"\n[DRY RUN] POST {endpoint}")
        print(json.dumps(payload, indent=4))
        return {"dry_run": True}

    try:
        response = session.post(
            f"{BASE_URL}{endpoint}",
            json=payload,
            timeout=20,
        )

        response.raise_for_status()

        try:
            return response.json()
        except ValueError:
            return {"success": True}

    except requests.RequestException as error:
        logging.error("POST %s failed: %s", endpoint, error)
        return {"error": str(error)}
    finally:
       
        time.sleep(REQUEST_DELAY)



# FETCH HOTEL DATA


def get_status():
    return api_get("/status")


def get_rooms():
    data = api_get("/rooms")

    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        for key in ("rooms", "data", "results"):
            if isinstance(data.get(key), list):
                return data[key]

    raise RuntimeError("Unexpected /rooms response format; refusing to continue with empty room data.")


def get_all_bookings():
    first_page = api_get("/bookings")

    if isinstance(first_page, list):
        bookings = first_page

    elif isinstance(first_page, dict):
        bookings = first_page.get(
            "bookings",
            first_page.get("data", first_page.get("results", []))
        )

        total_pages = safe_int(first_page.get("pages"), 1)

        if not isinstance(bookings, list):
            bookings = []

        for page in range(2, total_pages + 1):
            data = api_get(
                "/bookings",
                params={"page": page},
            )

            if isinstance(data, dict):
                page_bookings = data.get(
                    "bookings",
                    data.get("data", data.get("results", []))
                )

            elif isinstance(data, list):
                page_bookings = data

            else:
                page_bookings = []

            if isinstance(page_bookings, list):
                bookings.extend(page_bookings)

    else:
        raise RuntimeError("Unexpected /bookings response format.")

    if not isinstance(bookings, list):
        raise RuntimeError("The /bookings response did not contain a booking list.")

    unique = {}

    for booking in bookings:
        booking_id = booking.get("booking_id")

        if booking_id:
            unique[booking_id] = booking

    print(f"Fetched {len(unique)} unique bookings.")

    return list(unique.values())



# EVENT FETCHING


def normalize_event(event):
    return event if isinstance(event, dict) else {}


def fetch_new_events():
    """Fetch one event page; the cursor is committed only after processing."""
    cursor = state.get("event_cursor", 0)
    data = api_get("/events", params={"after": cursor})

    if isinstance(data, list):
        events = data
        next_cursor = cursor
    elif isinstance(data, dict):
        events = data.get("events", [])
        next_cursor = data.get("next", cursor)
    else:
        raise RuntimeError("Unexpected /events response format.")

    if not isinstance(events, list):
        raise RuntimeError("The /events response did not contain an event list.")

    normalized = [normalize_event(event) for event in events]
    return normalized, next_cursor


def commit_event_cursor(next_cursor):
    try:
        new_cursor = int(next_cursor)
        old_cursor = int(state.get("event_cursor", 0))
    except (TypeError, ValueError):
        raise RuntimeError(f"Invalid event cursor returned by API: {next_cursor!r}")

    if new_cursor < old_cursor:
        raise RuntimeError(
            f"Event cursor moved backwards ({old_cursor} -> {new_cursor}); not committing."
        )

    if LIVE_MODE and new_cursor != old_cursor:
        state["event_cursor"] = new_cursor
        save_state()


def hotel_time_minutes(value):
    match = re.search(r"(\d{1,2}):(\d{2})", str(value or ""))
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour * 60 + minute


def current_inspection_reservations(status):
    """Protect inspection rooms proactively until the inspection window ends.

    The inspection is at 17:11 and both rooms must remain empty and clean
    for one hour. Reserving them from the start of the hotel day prevents
    ordinary allocations from placing new guests in rooms 301 or 401 before
    an inspection notice is received.
    """
    now = hotel_time_minutes(status.get("hotel_time"))
    inspection_end = 18 * 60 + 11

    
    if now is None:
        logging.warning(
            "Hotel time is unavailable; keeping inspection rooms 301 and 401 reserved."
        )
        return set(INSPECTION_ROOMS)

    if now <= inspection_end:
        return set(INSPECTION_ROOMS)

    if state.get("inspection_reserved"):
        state["inspection_reserved"] = False
        save_state()
        logging.info(
            "Inspection reservation window ended; rooms 301 and 401 released."
        )

    return set()



# GENERAL HELPERS


def safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def get_booking_id(booking):
    return booking.get("booking_id") or booking.get("id")


def get_room_number(room):
    return safe_int(room.get("room"))


def get_booking_for_id(bookings, booking_id):
    for booking in bookings:
        if get_booking_id(booking) == booking_id:
            return booking

    return None


def get_room_for_number(rooms, room_number):
    for room in rooms:
        if get_room_number(room) == safe_int(room_number):
            return room

    return None


def room_size(room_type):
    room_type = str(room_type or "").lower()

    if "family" in room_type:
        return 3

    if "double" in room_type:
        return 2

    if "single" in room_type:
        return 1

    return 0


def booking_status(booking):
    return str(
        booking.get("status", "")
    ).strip().lower()


def is_pending_booking(booking):
    return booking_status(booking) in {
        "expected",
        "waiting",
        "arrived",
        "pending",
    }


def is_empty_room(room):
    return (
        not room.get("occupied_by")
        and room.get("cleaner_inside") is not True
    )


def is_room_available(room):
    return (
        is_empty_room(room)
        and room.get("clean") is True
    )



# ROOM / BOOKING VALIDATION


def check_room_booking_consistency(rooms, bookings):
    print("\n========== ROOM / BOOKING VALIDATION ==========")

    booking_map = {
        get_booking_id(booking): booking
        for booking in bookings
    }

    mismatches = []

    for room in rooms:
        occupied_by = room.get("occupied_by")

        if not occupied_by:
            continue

        booking = booking_map.get(occupied_by)

        if booking is None:
            mismatches.append(
                f"Room {room.get('room')} is occupied by "
                f"{occupied_by}, but its booking is missing."
            )
            continue

        status = booking_status(booking)

        if status in {
            "checked_out",
            "cancelled",
            "lost",
        }:
            mismatches.append(
                f"Room {room.get('room')} is occupied by "
                f"{occupied_by}, but booking status is {status}."
            )

    if mismatches:
        for mismatch in mismatches:
            print("WARNING:", mismatch)

        print(
            "Manual verification required before acting "
            "on mismatched rooms."
        )

    else:
        print("No room/booking mismatches found.")

    return mismatches



# ROOM REQUIREMENTS


def get_room_requirements(booking):
    minimum_size = room_size(
        booking.get("room_type")
    )

    minimum_floor = 1
    maximum_floor = 4

    comment = str(
        booking.get("comment", "")
    ).lower()

    raw_step_free = booking.get("step_free", False)
    step_free = raw_step_free is True or str(raw_step_free).strip().lower() in {
        "1", "true", "yes", "y"
    }

    accessibility_terms = (
        "wheelchair",
        "step-free",
        "step free",
        "no stairs",
        "ground floor",
        "accessible",
        "uses a wheelchair",
        "uses wheelchair",
    )

    if any(
        term in comment
        for term in accessibility_terms
    ):
        step_free = True

    if step_free:
        minimum_floor = 1
        maximum_floor = 1

    if any(term in comment for term in (
        "nothing above second floor",
        "no higher than second floor",
        "not above second floor",
        "below third floor",
        "no higher than floor 2",
    )):
        maximum_floor = min(maximum_floor, 2)

    if any(term in comment for term in (
        "floor 3 or higher",
        "at least floor 3",
    )):
        minimum_floor = max(minimum_floor, 3)

    if any(term in comment for term in (
        "floor 4 or higher",
        "at least floor 4",
    )):
        minimum_floor = max(minimum_floor, 4)

    larger_room_terms = (
        "bigger room",
        "larger room",
        "bigger bed",
        "larger bed",
        "extra space",
        "bigger bed than i booked",
    )

    if any(
        term in comment
        for term in larger_room_terms
    ):
        minimum_size = max(minimum_size, 2)

    return {
        "minimum_size": minimum_size,
        "minimum_floor": minimum_floor,
        "maximum_floor": maximum_floor,
        "step_free": step_free,
    }


def room_is_suitable(room, booking):
    requirements = get_room_requirements(booking)

    room_number = get_room_number(room)

    floor = safe_int(
        room.get("floor"),
        room_number // 100,
    )

    size = room_size(room.get("type"))

    if size < requirements["minimum_size"]:
        return False

    if floor < requirements["minimum_floor"]:
        return False

    if floor > requirements["maximum_floor"]:
        return False

    if requirements["step_free"] and floor != 1:
        return False

    return True


def suitable_empty_rooms(
    rooms,
    booking,
    clean_only=False,
):
    result = []

    for room in rooms:
        if not is_empty_room(room):
            continue

        if clean_only and room.get("clean") is not True:
            continue

        if room_is_suitable(room, booking):
            result.append(room)

    return result


# BOOKING PRIORITIES


def arrival_sort_value(booking):
    value = str(
        booking.get("arrival_time")
        or booking.get("checkin_time")
        or "23:59"
    ).strip().lower()

    match = re.search(
        r"(\d{1,2}):(\d{2})",
        value,
    )

    if not match:
        return 24 * 60

    hour = int(match.group(1))
    minute = int(match.group(2))

    if "pm" in value and hour != 12:
        hour += 12

    if "am" in value and hour == 12:
        hour = 0

    return hour * 60 + minute


def booking_priority(booking, rooms):
    suitable_count = len(
        suitable_empty_rooms(
            rooms,
            booking,
            clean_only=False,
        )
    )

    status = booking_status(booking)

    requirements = get_room_requirements(booking)

    return (
        0 if status == "waiting" else 1,
        0 if status == "arrived" else 1,
        suitable_count,
        0 if requirements["step_free"] else 1,
        -requirements["minimum_size"],
        arrival_sort_value(booking),
    )



# ROOM ALLOCATION


def choose_room(
    rooms,
    booking,
    reserved_rooms=None,
):
    reserved_rooms = reserved_rooms or set()

    candidates = []

    for room in rooms:
        room_number = get_room_number(room)

        if room_number in reserved_rooms:
            continue

        if not is_room_available(room):
            continue

        if not room_is_suitable(room, booking):
            continue

        candidates.append(room)

    if not candidates:
        return None

    candidates.sort(
        key=lambda room: (
            room_size(room.get("type")),
            safe_int(
                room.get("floor"),
                get_room_number(room) // 100,
            ),
            get_room_number(room),
        )
    )

    return candidates[0]


def allocate_rooms(
    rooms,
    bookings,
    reserved_rooms=None,
):
    reserved_rooms = reserved_rooms or set()

    pending = [
        booking
        for booking in bookings
        if is_pending_booking(booking)
        and not booking.get("room")
    ]

    pending.sort(
        key=lambda booking: booking_priority(
            booking,
            rooms,
        )
    )

    available_rooms = list(rooms)
    actions = []

    for booking in pending:
        room = choose_room(
            available_rooms,
            booking,
            reserved_rooms,
        )

        if room is None:
            print(
                f"No suitable clean room for "
                f"{get_booking_id(booking)} "
                f"({booking.get('guest')})"
            )
            continue

        room_number = get_room_number(room)

        actions.append({
            "booking_id": get_booking_id(booking),
            "room": room_number,
        })

        available_rooms = [
            item
            for item in available_rooms
            if get_room_number(item) != room_number
        ]

    return actions


def execute_allocations(actions):
    for action in actions:
        booking_id = action["booking_id"]
        room_number = action["room"]

        key = f"assign:{booking_id}:{room_number}"

        if key in state["planned_actions"]:
            continue

        print(
            f"Assigning {booking_id} to room {room_number}"
        )

        result = api_post(
            "/assign",
            {
                "booking_id": booking_id,
                "room": room_number,
            },
        )

        if not result.get("error"):
            remember("planned_actions", key)



# CLEANING


def start_cleaning(rooms, bookings, reserved_rooms=None):
    reserved_rooms = reserved_rooms or set()

    dirty_rooms = [
        room for room in rooms
        if is_empty_room(room)
        and room.get("clean") is False
        and (
            get_room_number(room) not in reserved_rooms
            or get_room_number(room) in INSPECTION_ROOMS
        )
    ]

    active_cleaners = sum(1 for room in rooms if room.get("cleaner_inside") is True)
    available_cleaners = max(0, MAX_CLEANERS - active_cleaners)

    if not dirty_rooms:
        print("No empty dirty rooms need cleaning.")
        return
    if available_cleaners == 0:
        print("Both cleaners are occupied.")
        return

    pending = [booking for booking in bookings if is_pending_booking(booking)]

    def priority(room):
        suitable = [booking for booking in pending if room_is_suitable(room, booking)]
        accessibility = any(get_room_requirements(b)["step_free"] for b in suitable)
        earliest = min((arrival_sort_value(b) for b in suitable), default=24 * 60)
        inspection_priority = 0 if get_room_number(room) in INSPECTION_ROOMS else 1
        return (inspection_priority, 0 if accessibility else 1, -len(suitable), earliest, get_room_number(room))

    dirty_rooms.sort(key=priority)
    print("\n========== CLEANING PRIORITIES ==========")

    started = 0
    for room in dirty_rooms:
        room_number = get_room_number(room)
        key = f"clean:{room_number}"

        
        if key in state["planned_actions"]:
            continue
        if started >= available_cleaners:
            break

        print(f"Starting cleaning: room {room_number}")
        result = api_post("/clean", {"room": room_number})
        if not result.get("error"):
            remember("planned_actions", key)
            remember("cleaning_rooms", room_number)
            started += 1

    if started == 0:
        print("No new cleaning requests were needed.")



# MESSAGE HANDLING


def get_message_object(event):
    message = event.get("message")

    if isinstance(message, dict):
        return message

    data = event.get("data")

    if isinstance(data, dict):
        nested = data.get("message")

        if isinstance(nested, dict):
            return nested

        return data

    return event


def classify_message(message):
    text = str(
        message.get("text")
        or message.get("message")
        or message.get("content")
        or ""
    ).lower()

    safety_terms = (
        "fire",
        "smoke",
        "gas leak",
        "gas smell",
        "injured",
        "injury",
        "unsafe",
        "danger",
        "hurt",
        "emergency",
        "electric shock",
    )

    refund_terms = (
        "refund",
        "money back",
        "compensation",
        "reimburse",
        "charge back",
    )

    maintenance_terms = (
        "broken",
        "not working",
        "doesn't work",
        "does not work",
        "leaking",
        "leak",
        "hot water",
        "no water",
        "shower",
        "ducha",
        "tap",
        "toilet",
        "air conditioning",
        "ac not",
        "heating",
        "electricity",
        "light not",
    )

    if any(term in text for term in safety_terms):
        return "safety"

    if any(term in text for term in refund_terms):
        return "refund"

    if any(term in text for term in maintenance_terms):
        return "maintenance"

    if any(term in text for term in (
        "early check",
        "check in early",
        "check-in early",
        "arrive early",
    )):
        return "early_checkin"

    if any(term in text for term in (
        "breakfast",
        "wifi",
        "wi-fi",
        "internet",
        "checkout",
        "check-out",
        "check out",
        "restaurant",
        "opening hours",
    )):
        return "information"

    return "general"


def build_message_reply(category):
    if category == "safety":
        return (
            "Thank you for informing us. We are treating this as "
            "an urgent safety matter and have escalated it to hotel "
            "management. Please keep away from the affected area "
            "if it is unsafe.",
            ["safety", "urgent"],
            True,
        )

    if category == "refund":
        return (
            "Thank you for contacting us. I have forwarded your "
            "refund request to the hotel manager for review. Only "
            "the manager can approve a refund, and the team will "
            "follow up with you.",
            ["refund", "manager"],
            True,
        )

    if category == "maintenance":
        return (
            "Thank you for letting us know. We are sorry for the "
            "inconvenience. I have forwarded the maintenance issue "
            "to our team so it can be checked.",
            ["maintenance"],
            False,
        )

    if category == "early_checkin":
        return (
            "Thank you for your message. We will check room "
            "availability and do our best to accommodate an early "
            "check-in. Early check-in cannot be guaranteed until "
            "a suitable room is ready.",
            ["checkin", "availability"],
            False,
        )

    if category == "information":
        return (
            "Thank you for your message. Our team will be happy "
            "to help with your query. Please let us know if you "
            "need any further assistance.",
            ["information"],
            False,
        )

    return (
        "Thank you for contacting us. We have received your "
        "message and our team will be happy to assist you.",
        ["general"],
        False,
    )


def find_message_room(message, bookings):
    booking_id = (
        message.get("booking_id")
        or message.get("reservation_id")
    )

    if booking_id:
        booking = get_booking_for_id(
            bookings,
            booking_id,
        )

        if booking and booking.get("room"):
            return safe_int(booking["room"])

    if message.get("room"):
        return safe_int(message["room"])

    guest_name = str(
        message.get("guest")
        or message.get("guest_name")
        or ""
    ).strip().lower()

    if guest_name:
        for booking in bookings:
            name = str(
                booking.get("guest", "")
            ).strip().lower()

            if (
                name == guest_name
                and booking.get("room")
            ):
                return safe_int(booking["room"])

    return None


def repair_room(room_number):
    room_number = safe_int(room_number)
    if not room_number:
        logging.warning("Cannot create a repair request without a valid room number.")
        return False

    key = f"repair:{room_number}"
    if key in state["planned_actions"]:
        return True

    print(f"Requesting repair for room {room_number}")
    result = api_post("/repair", {"room": room_number})
    if result.get("error"):
        return False

    remember("planned_actions", key)
    remember("repaired_rooms", room_number)
    return True


def process_message(event, bookings):
    message = get_message_object(event)
    message_id = (
        message.get("message_id")
        or message.get("id")
        or event.get("message_id")
    )

    if not message_id:
        logging.warning("Message has no ID. It cannot be safely replied to.")
        return False

    category = classify_message(message)
    already_replied = message_id in state["replied_messages"]

    if not already_replied:
        reply, topics, escalate = build_message_reply(category)
        print(f"\nMessage: {message_id}")
        print(f"Category: {category}")
        print(f"Reply: {reply}")
        print(f"Escalate: {escalate}")

        result = api_post(
            "/reply",
            {
                "message_id": message_id,
                "text": reply,
                "topics": topics,
                "escalate": escalate,
            },
        )
        if result.get("error"):
            return False
        remember("replied_messages", message_id)

    if category == "maintenance":
        room_number = find_message_room(message, bookings)
        if room_number and not repair_room(room_number):
            return False

    return True



# INSPECTION NOTICE


def event_text(event):
    parts = []

    for key in (
        "text",
        "message",
        "comment",
        "description",
        "notice",
    ):
        value = event.get(key)

        if isinstance(value, str):
            parts.append(value)

        elif isinstance(value, dict):
            for nested_key in (
                "text",
                "message",
                "description",
            ):
                nested = value.get(nested_key)

                if isinstance(nested, str):
                    parts.append(nested)

    data = event.get("data")

    if isinstance(data, dict):
        for key in (
            "text",
            "message",
            "comment",
            "description",
            "notice",
        ):
            value = data.get(key)

            if isinstance(value, str):
                parts.append(value)

    return " ".join(parts)


def handle_inspection_notice(rooms, bookings):
    print("\n========== INSPECTION NOTICE ==========")
    print("Rooms 301 and 401 must be empty and clean for the inspection.")
    state["inspection_reserved"] = True
    save_state()
    reserved_rooms = set(INSPECTION_ROOMS)
    all_actions_succeeded = True

    for room_number in sorted(INSPECTION_ROOMS):
        room = get_room_for_number(rooms, room_number)
        if not room:
            logging.error("Inspection room %s is missing from /rooms data.", room_number)
            all_actions_succeeded = False
            continue

        occupied_by = room.get("occupied_by")
        if not occupied_by:
            print(f"Room {room_number} is already empty.")
            if room.get("clean") is False:
                print(f"Room {room_number} is dirty and will be prioritized for cleaning.")
            continue

        booking = get_booking_for_id(bookings, occupied_by)
        if not booking:
            logging.error("Room %s occupant %s has no matching booking; manual review required.", room_number, occupied_by)
            all_actions_succeeded = False
            continue

        if booking_status(booking) != "in_house":
            logging.error(
                "Room %s occupant %s has status %s; refusing automatic relocation.",
                room_number, occupied_by, booking_status(booking)
            )
            all_actions_succeeded = False
            continue

        replacement = choose_room(rooms, booking, reserved_rooms)
        if replacement is None:
            logging.error("No suitable clean replacement for %s from room %s.", booking.get("guest"), room_number)
            all_actions_succeeded = False
            continue

        replacement_number = get_room_number(replacement)
        key = f"inspection_move:{get_booking_id(booking)}:{room_number}:{replacement_number}"
        if key in state["planned_actions"]:
            reserved_rooms.add(replacement_number)
            continue

        print(f"Relocation plan: {get_booking_id(booking)} from {room_number} to {replacement_number}")
        result = api_post("/assign", {"booking_id": get_booking_id(booking), "room": replacement_number})
        if result.get("error"):
            all_actions_succeeded = False
        else:
            remember("planned_actions", key)
            reserved_rooms.add(replacement_number)

    print("Refresh room data and confirm vacancy before the inspection.")
    return reserved_rooms, all_actions_succeeded



# EVENT PROCESSING


def event_room_number(event):
    candidates = [event.get("room"), event.get("room_number")]
    data = event.get("data")
    if isinstance(data, dict):
        candidates.extend([data.get("room"), data.get("room_number")])
    for value in candidates:
        if value is not None:
            number = safe_int(value)
            if number:
                return number
    return None


def process_events(events, rooms, bookings):
    reserved_rooms = set(INSPECTION_ROOMS) if state.get("inspection_reserved") else set()
    all_events_succeeded = True

    for event in events:
        event_id = event.get("event_id") or event.get("id")
        if event_id and event_id in state["processed_events"]:
            continue

        event_type = str(event.get("type") or event.get("event") or "").lower()
        print(f"\nProcessing event: {event_type or 'unknown'}")
        event_succeeded = True

        if event_type in ("message.received", "message_received"):
            event_succeeded = process_message(event, bookings)

        elif event_type in ("booking.cancelled", "booking_cancelled"):
            print("Booking cancellation received.")
        elif event_type in ("booking.created", "booking.changed", "booking_created", "booking_changed"):
            print("Booking update received.")
        elif event_type in ("guest.arrived", "guest_arrived"):
            print("Guest arrival received.")
        elif event_type in ("guest.checked_out", "guest_checked_out"):
            print("Guest checkout received.")
        elif event_type in ("cleaning.finished", "cleaning_finished"):
            room_number = event_room_number(event)
            if room_number:
                forget("planned_actions", f"clean:{room_number}")
                forget("cleaning_rooms", room_number)
                print(f"Cleaning completed for room {room_number}.")
            else:
                logging.warning("Cleaning completion event has no room number.")
        elif event_type in ("repair.finished", "repair_finished"):
            room_number = event_room_number(event)
            if room_number:
                forget("planned_actions", f"repair:{room_number}")
                forget("repaired_rooms", room_number)
                print(f"Repair completed for room {room_number}.")
            else:
                logging.warning("Repair completion event has no room number.")
        elif event_type == "notice":
            notice = event_text(event)
            print("NOTICE:", notice)
            notice_lower = notice.lower()
            if "301" in notice and "401" in notice and ("empty" in notice_lower or "inspection" in notice_lower):
                notice_rooms, notice_ok = handle_inspection_notice(rooms, bookings)
                reserved_rooms.update(notice_rooms)
                event_succeeded = event_succeeded and notice_ok
        else:
            print("Event details:", event)
            

        if event_succeeded and event_id:
            remember("processed_events", event_id)
        elif not event_succeeded:
            all_events_succeeded = False
            logging.error("Event %s was not fully handled; cursor will not advance.", event_id)

    return reserved_rooms, all_events_succeeded


# DISPLAY



def display_hotel_status(status):
    print("\n========== HOTEL STATUS ==========")
    print("Hotel time:", status.get("hotel_time"))
    print("Finished:", status.get("finished"))


def display_room_summary(rooms, reserved_rooms=None):
    reserved_rooms = reserved_rooms or set()
    occupied = sum(
        1
        for room in rooms
        if room.get("occupied_by")
    )

    available = sum(
        1
        for room in rooms
        if is_room_available(room)
        and get_room_number(room) not in reserved_rooms
    )

    dirty = sum(
        1
        for room in rooms
        if is_empty_room(room)
        and room.get("clean") is False
    )

    print("\n========== ROOM SUMMARY ==========")
    print("Total rooms:", len(rooms))
    print("Occupied rooms:", occupied)
    print("Available clean rooms:", available)
    print("Dirty empty rooms:", dirty)

    print("\n========== AVAILABLE ROOMS ==========")

    for room in rooms:
        if is_room_available(room) and get_room_number(room) not in reserved_rooms:
            print(
                f"Room {room.get('room')} | "
                f"Type: {room.get('type')} | "
                f"Floor: {room.get('floor')}"
            )

    if reserved_rooms:
        print(
            "Inspection-reserved rooms (not available for allocation):",
            ", ".join(str(number) for number in sorted(reserved_rooms)),
        )


def display_pending_bookings(bookings):
    print("\n========== PENDING BOOKINGS ==========")

    pending = [
        booking
        for booking in bookings
        if is_pending_booking(booking)
    ]

    if not pending:
        print("No pending bookings.")
        return

    for booking in pending:
        print(
            f"{get_booking_id(booking)} | "
            f"Guest: {booking.get('guest')} | "
            f"Type: {booking.get('room_type')} | "
            f"Status: {booking.get('status')} | "
            f"Room: {booking.get('room')} | "
            f"Arrival: {booking.get('arrival_time')}"
        )



# MAIN CYCLE


def run_one_cycle():
    print("\n" + "=" * 55)
    print("HOTEL AUTOMATION SYSTEM")
    print("=" * 55)

    print(
        "Mode:",
        "LIVE" if LIVE_MODE else "DRY RUN"
    )

    print("\nFetching hotel information...")

    status = get_status()
    rooms = get_rooms()
    bookings = get_all_bookings()
    events, next_event_cursor = fetch_new_events()

    active_inspection_rooms = current_inspection_reservations(status)

    display_hotel_status(status)
    display_room_summary(rooms, active_inspection_rooms)
    display_pending_bookings(bookings)

    mismatches = check_room_booking_consistency(
        rooms,
        bookings,
    )

    print("\n========== EVENT PROCESSING ==========")

    reserved_rooms, events_succeeded = process_events(
        events,
        rooms,
        bookings,
    )
    reserved_rooms.update(active_inspection_rooms)

    if events_succeeded:
        commit_event_cursor(next_event_cursor)
    else:
        logging.error("Some events need attention; event cursor was not advanced.")

   
    rooms = get_rooms()

    print("\n========== CLEANING ==========")

    start_cleaning(
        rooms,
        bookings,
        reserved_rooms,
    )

    rooms = get_rooms()

    
    if mismatches:
        print(
            "\nWARNING: Room/booking mismatches exist. "
            "Automatic room allocation skipped."
        )

    else:
        print("\n========== ROOM ALLOCATION ==========")

        allocations = allocate_rooms(
            rooms,
            bookings,
            reserved_rooms,
        )

        if allocations:
            for action in allocations:
                print(
                    f"Planned: booking "
                    f"{action['booking_id']} "
                    f"-> room {action['room']}"
                )

            execute_allocations(allocations)

        else:
            print("No new room allocations required.")

    print("\n========== CYCLE COMPLETE ==========")

    if status.get("finished") is True:
        print("Hotel day finished.")



# ENTRY POINT


def main():
    try:
        if LIVE_MODE:
            while True:
                status = get_status()

                if status.get("finished") is True:
                    print("Hotel day finished. Stopping.")
                    break

                run_one_cycle()
                time.sleep(POLL_INTERVAL)

        else:
            for cycle in range(DRY_RUN_MAX_CYCLES):
                print(f"\nDRY-RUN CYCLE {cycle + 1}")
                run_one_cycle()

    except KeyboardInterrupt:
        print("\nAutomation stopped by user.")

    except Exception as error:
        logging.exception(
            "Unexpected error: %s",
            error,
        )

    finally:
        save_state()


if __name__ == "__main__":
    main()
