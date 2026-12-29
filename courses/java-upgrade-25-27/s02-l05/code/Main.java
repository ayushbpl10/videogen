/// Entry point demonstrating **JEP 458** multi-file source-code launch.
/// Run directly with: `java Main.java` (no manual `javac` step).
public class Main {
    public static void main(String[] args) {
        System.out.println(Greeter.greet(args.length > 0 ? args[0] : "JDK 25 LTS"));
    }
}
