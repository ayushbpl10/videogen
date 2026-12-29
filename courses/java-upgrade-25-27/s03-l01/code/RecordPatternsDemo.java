public class RecordPatternsDemo {
    record Point(int x, int y) {}
    record Rect(Point topLeft, Point bottomRight) {}

    static int area(Object shape) {
        return switch (shape) {
            case Rect(Point(int x1, int y1), Point(int x2, int y2)) ->
                Math.abs((x2 - x1) * (y2 - y1));
            case Point _ -> 0;
            default -> throw new IllegalArgumentException("Unsupported: " + shape);
        };
    }

    public static void main(String[] args) {
        var r = new Rect(new Point(0, 0), new Point(5, 8));
        System.out.println("Area = " + area(r));
    }
}
