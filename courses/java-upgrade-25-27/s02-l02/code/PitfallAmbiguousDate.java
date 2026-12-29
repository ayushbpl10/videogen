// INTENTIONAL PITFALL — Fails compilation on JDK 25!
// Both java.base (java.util.Date) and java.sql (java.sql.Date) export a type named Date.
import module java.base;
import module java.sql;

public class PitfallAmbiguousDate {
    public static void main(String[] args) {
        Date d = new Date();
        System.out.println(d);
    }
}
