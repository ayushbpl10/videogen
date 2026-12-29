import java.util.List;

public class LegacyHello {
    public static void main(String[] args) {
        List<String> versions = List.of("Java 8", "Java 17", "Java 21");
        System.out.println("Upgrading from: " + String.join(" -> ", versions));
    }
}
