// JDK 25 (--enable-preview, JEP 507) / JDK 27 (--enable-preview, JEP 532)
public class PrimitivePatternsDemo {
    static String classify(int status) {
        return switch (status) {
            case 200 -> "OK";
            case int s when s >= 400 && s < 500 -> "Client Error: " + s;
            case int s when s >= 500 -> "Server Error: " + s;
            default -> "Other: " + status;
        };
    }

    static String checkSafeByte(int value) {
        // Matches ONLY when converting int -> byte is exact (no loss of precision/range!)
        if (value instanceof byte b) {
            return "Fits safely in byte: " + b;
        }
        return "Would truncate byte: " + value;
    }

    public static void main(String[] args) {
        System.out.println(classify(404));
        System.out.println(checkSafeByte(42));
        System.out.println(checkSafeByte(1000));
    }
}
