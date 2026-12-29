public class SealedDemo {
    sealed interface PaymentResult permits Approved, Declined, Pending {}
    record Approved(String authCode) implements PaymentResult {}
    record Declined(String reason) implements PaymentResult {}
    record Pending(long retryAfterSec) implements PaymentResult {}

    static String describe(PaymentResult result) {
        return switch (result) {
            case Approved a -> "APPROVED (" + a.authCode() + ")";
            case Declined d -> "DECLINED: " + d.reason();
            case Pending p -> "PENDING (retry in " + p.retryAfterSec() + "s)";
        };
    }

    public static void main(String[] args) {
        System.out.println(describe(new Approved("A1B2")));
        System.out.println(describe(new Declined("insufficient_funds")));
        System.out.println(describe(new Pending(30)));
    }
}
