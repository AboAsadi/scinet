"""Transport-independent recovery and conservative event classification."""
from dataclasses import dataclass
import json
from scinet_events import parse_event

# These are generic labels, not a verified Sci-Net protocol contract.
EVENT_LABELS = {
    "new": "new_candidate", "created": "new_candidate",
    "request_created": "new_candidate", "updated": "updated_candidate",
    "request_updated": "updated_candidate", "reserved": "reserved_candidate",
    "request_reserved": "reserved_candidate", "released": "released_candidate",
    "request_released": "released_candidate", "solved": "solved_candidate",
}
def classify(frame):
    event = parse_event(frame)
    if event is None:
        return "ignored"
    value = json.loads(frame)
    # Never treat an arbitrary request-shaped packet as an available new request.
    markers = set()
    for obj in (value, value["request"], value["request"].get("request")):
        if not isinstance(obj, dict):
            continue
        for key in ("event", "action", "type", "status", "state"):
            label = obj.get(key)
            if isinstance(label, str) and label.lower() in EVENT_LABELS:
                markers.add(EVENT_LABELS[label.lower()])
    return next(iter(markers)) if len(markers) == 1 else "unknown"

@dataclass
class Recovery:
    """Backoff for transport failures; stop after one unconfirmed auth renewal."""
    base: float = 2.0
    maximum: float = 60.0
    failures: int = 0
    auth_attempted: bool = False

    def next_delay(self, jitter=0.5):
        self.failures += 1
        ceiling = min(self.maximum, self.base * 2 ** min(self.failures-1, 10))
        return ceiling * (0.5 + 0.5 * max(0.0, min(1.0, jitter)))

    def healthy(self):
        self.failures = 0
        self.auth_attempted = False

    def renew_session(self):
        if self.auth_attempted:
            return False
        self.auth_attempted = True
        return True

def event_kind_value(value):
    if not isinstance(value,dict) or not isinstance(value.get('request'),dict):
        return 'unknown'
    outer=value['request']
    objects=(value,outer,outer.get('request'))
    labels=set()
    creation=False
    for obj in objects:
        if not isinstance(obj,dict):
            continue
        for k in ('event','action','type','status','state'):
            marker=obj.get(k)
            if isinstance(marker,str):
                marker=marker.casefold()
                if marker in EVENT_LABELS:
                    labels.add(EVENT_LABELS[marker])
                if k in ('event','action','type') and marker in ('new','created','request_created'):
                    creation=True
    if labels=={'new_candidate'} and creation:
        return 'new_candidate'
    return next(iter(labels)) if len(labels)==1 and 'new_candidate' not in labels else 'unknown'

def event_kind(frame):
    try:
        value=json.loads(frame)
    except (ValueError,TypeError,RecursionError):
        return 'unknown'
    return event_kind_value(value)
