public class VariablesDemo {
    public static void main(String[] args) {
        int age = 28;
        double balance = 1499.75;
        boolean active = true;
        String name = "Ada";
        var summary = """
            User: %s | Age: %d | Balance: %.2f | Active: %s
            """.formatted(name, age, balance, active).strip();
        System.out.println(summary);
    }
}
