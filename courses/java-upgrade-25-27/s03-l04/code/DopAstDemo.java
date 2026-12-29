public class DopAstDemo {
    sealed interface Expr permits Num, Add, Mul {}
    record Num(double value) implements Expr {}
    record Add(Expr left, Expr right) implements Expr {}
    record Mul(Expr left, Expr right) implements Expr {}

    static double eval(Expr expr) {
        return switch (expr) {
            case Num(double v) -> v;
            case Add(Expr l, Expr r) -> eval(l) + eval(r);
            case Mul(Expr l, Expr r) -> eval(l) * eval(r);
        };
    }

    public static void main(String[] args) {
        Expr tree = new Mul(new Add(new Num(2), new Num(3)), new Num(4));
        System.out.println("Result = " + eval(tree));
    }
}
