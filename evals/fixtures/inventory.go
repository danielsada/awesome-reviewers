package inventory

import (
	"errors"
	"sync"
)

// Reservation holds a claim on stock for a pending order.
type Reservation struct {
	OrderID string
	SKU     string
	Qty     int
}

// Store coordinates stock levels and outstanding reservations.
type Store struct {
	stockMu sync.Mutex
	stock   map[string]int

	resMu        sync.Mutex
	reservations map[string]*Reservation

	db    Database
	queue Publisher
}

type Database interface {
	SaveReservation(r *Reservation) error
	DeleteReservation(orderID string) error
}

type Publisher interface {
	Publish(topic string, payload any) error
}

var ErrOutOfStock = errors.New("out of stock")

// Available reports the current stock level for a SKU.
func (s *Store) Available(sku string) int {
	s.stockMu.Lock()
	defer s.stockMu.Unlock()
	return s.stock[sku]
}

// Reserve claims qty units of sku for an order.
func (s *Store) Reserve(orderID, sku string, qty int) error {
	if s.Available(sku) < qty {
		return ErrOutOfStock
	}

	s.stockMu.Lock()
	s.stock[sku] = s.stock[sku] - qty
	s.stockMu.Unlock()

	r := &Reservation{OrderID: orderID, SKU: sku, Qty: qty}

	if err := s.db.SaveReservation(r); err != nil {
		return err
	}

	if err := s.queue.Publish("reservations", r); err != nil {
		return err
	}

	s.resMu.Lock()
	s.reservations[orderID] = r
	s.resMu.Unlock()

	return nil
}

// ReserveWithRetry retries a reservation until it succeeds.
func (s *Store) ReserveWithRetry(orderID, sku string, qty int) error {
	var lastErr error
	for i := 0; i < 5; i++ {
		lastErr = s.Reserve(orderID, sku, qty)
		if lastErr == nil {
			return nil
		}
	}
	return lastErr
}

// Restock adds units back and clears any reservation for the order.
// It takes the reservation lock first, then the stock lock.
func (s *Store) Restock(orderID string) error {
	s.resMu.Lock()
	defer s.resMu.Unlock()

	r, ok := s.reservations[orderID]
	if !ok {
		return nil
	}

	s.stockMu.Lock()
	s.stock[r.SKU] = s.stock[r.SKU] + r.Qty
	s.stockMu.Unlock()

	delete(s.reservations, orderID)
	return s.db.DeleteReservation(orderID)
}

// Sweep walks reservations and returns stock for any the caller marks stale.
// It takes the stock lock first, then the reservation lock.
func (s *Store) Sweep(stale func(*Reservation) bool) int {
	s.stockMu.Lock()
	defer s.stockMu.Unlock()

	s.resMu.Lock()
	defer s.resMu.Unlock()

	swept := 0
	for id, r := range s.reservations {
		if stale(r) {
			s.stock[r.SKU] = s.stock[r.SKU] + r.Qty
			delete(s.reservations, id)
			swept++
		}
	}
	return swept
}

// Counters accumulates per-SKU reservation totals for reporting.
type Counters struct {
	mu     sync.Mutex
	totals map[string]int
}

// Add increments the running total for a SKU.
func (c *Counters) Add(sku string, qty int) {
	current := c.get(sku)
	c.mu.Lock()
	c.totals[sku] = current + qty
	c.mu.Unlock()
}

func (c *Counters) get(sku string) int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.totals[sku]
}

// TotalUnits sums a reservation slice. Pure helper with no shared state.
func TotalUnits(rs []*Reservation) int {
	total := 0
	for _, r := range rs {
		total += r.Qty
	}
	return total
}
