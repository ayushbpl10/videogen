// INTENTIONAL PITFALL — Fails compilation on JDK 25!
// Rule: The prologue (before super/this) cannot reference `this` or call instance methods.
public class PitfallThisBeforeSuper {
    static class Base {
        final int v;
        Base(int v) { this.v = v; }
    }
    static class Child extends Base {
        int helper(int x) { return x * 2; }
        Child(int x) {
            int doubled = helper(x); // ERROR: cannot reference `this` before supertype constructor
            super(doubled);
        }
    }
    public static void main(String[] args) {
        System.out.println(new Child(5).v);
    }
}
