import java.util.List;
import java.util.Map;
import java.util.Set;

public class CollectionsBasicsDemo {
    public static void main(String[] args) {
        var list = List.of("Java 21", "Java 25", "Java 27");
        var set = Set.of("READ", "WRITE");
        var map = Map.of("LTS", 25, "Latest", 27);
        System.out.println("first=" + list.getFirst() + ", last=" + list.getLast());
        System.out.println("perms=" + set.contains("READ") + ", lts=" + map.get("LTS"));
    }
}
