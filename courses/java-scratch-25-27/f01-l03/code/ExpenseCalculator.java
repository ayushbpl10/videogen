public class ExpenseCalculator {
    static double total(double[] amounts) {
        double sum = 0.0;
        for (double a : amounts) sum += a;
        return sum;
    }

    static double average(double[] amounts) {
        return amounts.length == 0 ? 0.0 : total(amounts) / amounts.length;
    }

    public static void main(String[] args) {
        double[] expenses = { 12.50, 45.00, 18.25, 24.25 };
        System.out.printf("Total: %.2f | Average: %.2f%n", total(expenses), average(expenses));
    }
}
