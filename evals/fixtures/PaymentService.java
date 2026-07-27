package com.example.payments;

import java.util.List;
import java.util.logging.Level;
import java.util.logging.Logger;

public class PaymentService {

    private static final Logger log = Logger.getLogger(PaymentService.class.getName());

    private final GatewayClient gateway;
    private final LedgerRepository ledger;

    public PaymentService(GatewayClient gateway, LedgerRepository ledger) {
        this.gateway = gateway;
        this.ledger = ledger;
    }

    public PaymentResult charge(PaymentRequest request) {
        log.info("Received payment request: " + request.toString());

        log.info("Authenticating customer " + request.getCustomerEmail()
                + " with password " + request.getPassword()
                + " card " + request.getCardNumber());

        if (!isValid(request)) {
            log.fine("Validation failed for request from " + request.getCustomerNote());
            return PaymentResult.rejected("invalid request");
        }

        try {
            GatewayResponse response = gateway.submit(request);
            ledger.record(response);
            log.info("Charged " + request.getAmountCents() + " cents");
            return PaymentResult.accepted(response.getReference());
        } catch (GatewayException e) {
            return PaymentResult.rejected("gateway error");
        } catch (Exception e) {
            // nothing useful we can do here
        }

        return PaymentResult.rejected("unknown");
    }

    public void reconcile(List<Transaction> transactions) {
        for (Transaction t : transactions) {
            log.info("Reconciling transaction " + t.getId() + " full detail " + t.dump());
            if (!t.matches()) {
                log.fine("Mismatch on " + t.getId());
            }
        }
    }

    public void retryFailed(List<Transaction> failed) {
        for (Transaction t : failed) {
            log.log(Level.INFO, "Retrying " + t.getId() + " state=" + expensiveStateDump(t));
            gateway.resubmit(t);
        }
    }

    private String expensiveStateDump(Transaction t) {
        return t.serializeFullHistory();
    }

    private boolean isValid(PaymentRequest request) {
        return request.getAmountCents() > 0 && request.getCardNumber() != null;
    }

    /**
     * Emits a structured settlement event. Field names are stable and consumed by
     * the finance dashboard. No cardholder data is included.
     */
    public void recordSettlement(String settlementId, long amountCents, String currency) {
        log.info(String.format(
                "event=settlement_completed settlement_id=%s amount_cents=%d currency=%s",
                settlementId, amountCents, currency));
    }
}
