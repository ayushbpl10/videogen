import java.lang.ScopedValue;

public class ScopedValuesDemo {
    private static final ScopedValue<String> TENANT_ID = ScopedValue.newInstance();

    static void handleRequest() {
        String tenant = TENANT_ID.orElse("anonymous");
        System.out.println("Handling request for tenant: " + tenant);
    }

    public static void main(String[] args) {
        ScopedValue.where(TENANT_ID, "org-acme").run(ScopedValuesDemo::handleRequest);
        // Outside scope: safely unbound!
        // NOTE: In final JDK 25 (JEP 506), TENANT_ID.orElse(null) throws NullPointerException!
        System.out.println("After scope, bound? " + TENANT_ID.isBound() + ", fallback=" + TENANT_ID.orElse("none"));
    }
}
