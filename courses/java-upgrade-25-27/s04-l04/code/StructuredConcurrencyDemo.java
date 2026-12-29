// JDK 25 (JEP 505, --enable-preview) / JDK 27 (JEP 533, --enable-preview)
import java.time.Duration;
import java.util.concurrent.StructuredTaskScope;
import java.util.concurrent.StructuredTaskScope.Joiner;

public class StructuredConcurrencyDemo {
    static String fetchUser() { return "Ada"; }
    static String fetchOrder() { return "ORD-42"; }

    public static void main(String[] args) throws InterruptedException {
        try (var scope = StructuredTaskScope.open(
                Joiner.allSuccessfulOrThrow(),
                cfg -> cfg.withTimeout(Duration.ofSeconds(2)))) {
            var user = scope.fork(StructuredConcurrencyDemo::fetchUser);
            var order = scope.fork(StructuredConcurrencyDemo::fetchOrder);
            scope.join();
            System.out.println(user.get() + " -> " + order.get());
        }
    }
}
