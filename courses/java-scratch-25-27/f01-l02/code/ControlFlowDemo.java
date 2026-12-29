public class ControlFlowDemo {
    public static void main(String[] args) {
        int score = 88;
        String grade = switch (score / 10) {
            case 10, 9 -> "A";
            case 8 -> "B";
            case 7 -> "C";
            default -> "Review";
        };
        System.out.println("Score " + score + " -> Grade " + grade);
        for (int i = 1; i <= 3; i++) {
            System.out.println("Round " + i);
        }
    }
}
