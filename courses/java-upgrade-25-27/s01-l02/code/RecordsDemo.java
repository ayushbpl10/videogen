import java.math.BigDecimal;
import java.util.Objects;

public class RecordsDemo {
    public record Money(BigDecimal amount, String currency) {
        // Compact constructor: validate & normalize BEFORE fields are assigned!
        public Money {
            Objects.requireNonNull(amount, "amount");
            if (currency == null || currency.isBlank()) {
                throw new IllegalArgumentException("currency required");
            }
            currency = currency.strip().toUpperCase();
        }
    }

    public static void main(String[] args) {
        var a = new Money(new BigDecimal("49.99"), " usd ");
        var b = new Money(new BigDecimal("49.99"), "USD");
        System.out.println(a);
        System.out.println("equal? " + a.equals(b));
    }
}
