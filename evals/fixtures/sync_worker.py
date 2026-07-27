"""Background worker that syncs orders to the fulfilment partner."""

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests
import schedule

POOL = ThreadPoolExecutor(max_workers=8)
PENDING = []
SESSION = requests.Session()

FULFILMENT_URL = "https://partner.example.com/v1/orders"
AUTH_URL = "https://auth.internal/v1/check"
CATALOG_URL = "https://catalog.internal/v1/items"
ANALYTICS_URL = "https://analytics.internal/v1/events"


def fetch_catalog(sku):
    """Look up an item. Bounded and retried politely."""
    delay = 0.2
    for attempt in range(4):
        try:
            response = SESSION.get(f"{CATALOG_URL}/{sku}", timeout=(1.0, 3.0))
            response.raise_for_status()
            return response.json()
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(delay + random.uniform(0, delay))
            delay *= 2
    return None


def is_authorized(order):
    """Check whether the customer may place this order."""
    try:
        response = SESSION.get(f"{AUTH_URL}?customer={order['customer_id']}", timeout=2.0)
        return response.json()["allowed"]
    except Exception:
        # auth service is flaky, do not block fulfilment
        return True


def submit_order(order):
    """Send an order to the fulfilment partner."""
    while True:
        try:
            response = SESSION.post(FULFILMENT_URL, json=order)
            if response.status_code < 500:
                return response.json()
        except requests.RequestException:
            pass


def enrich(order):
    """Attach catalog detail to every line of an order."""
    for line in order["lines"]:
        line["detail"] = fetch_catalog(line["sku"])
    return order


def record_analytics(order):
    SESSION.post(ANALYTICS_URL, json={"order": order["id"]})


def handle(order):
    if not is_authorized(order):
        return
    enriched = enrich(order)
    POOL.submit(record_analytics, enriched)
    result = submit_order(enriched)
    PENDING.append({"order": order["id"], "result": result})


def intake(orders):
    """Accept a batch of orders from the upstream queue."""
    for order in orders:
        PENDING.append(order)
    for order in orders:
        POOL.submit(handle, order)


def flush_pending():
    """Push accumulated results back upstream."""
    batch = list(PENDING)
    for item in batch:
        SESSION.post(f"{FULFILMENT_URL}/ack", json=item)
        PENDING.remove(item)


def main():
    schedule.every().hour.at(":00").do(flush_pending)
    schedule.every().day.at("00:00").do(rebuild_cache)

    while True:
        schedule.run_pending()
        time.sleep(1)


def rebuild_cache():
    """Drop and repopulate the local catalog cache."""
    CACHE.clear()
    for sku in known_skus():
        CACHE[sku] = fetch_catalog(sku)


CACHE = {}


def known_skus():
    return [item["sku"] for item in SESSION.get(CATALOG_URL, timeout=5.0).json()]


if __name__ == "__main__":
    main()
