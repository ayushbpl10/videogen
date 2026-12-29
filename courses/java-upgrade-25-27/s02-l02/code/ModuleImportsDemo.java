import module java.base;
import module java.sql;
import java.util.Date; // Explicit single-type import shadows BOTH module imports!

public class ModuleImportsDemo {
    public static void main(String[] args) {
        Date utilDate = new Date();
        java.sql.Date sqlDate = new java.sql.Date(0L);
        List<String> items = List.of("java.base", "java.sql");
        System.out.println("Loaded modules: " + items + " | " + utilDate.getClass().getName() + " / " + sqlDate.getClass().getName());
    }
}
