public class PatternMatchingDemo {
    static String format(Object value) {
        return switch (value) {
            case null -> "null-value";
            case String s when s.isBlank() -> "blank-string";
            case String s -> "str(" + s.length() + "): " + s;
            case Integer i -> "int: " + i;
            default -> "other: " + value.getClass().getSimpleName();
        };
    }

    public static void main(String[] args) {
        for (Object item : new Object[] { null, "  ", "Java 25", 27, 3.14 }) {
            System.out.println(format(item));
        }
    }
}
