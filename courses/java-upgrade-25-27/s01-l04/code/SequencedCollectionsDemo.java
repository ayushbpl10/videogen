import java.util.LinkedHashMap;
import java.util.List;

public class SequencedCollectionsDemo {
    public static void main(String[] args) {
        var versions = List.of("8", "17", "21", "25");
        System.out.println("first=" + versions.getFirst() + ", last=" + versions.getLast());
        System.out.println("reversed=" + versions.reversed());

        var map = new LinkedHashMap<String, Integer>();
        map.putFirst("JDK 21", 2023);
        map.putLast("JDK 25", 2025);
        System.out.println("firstEntry=" + map.firstEntry() + ", lastEntry=" + map.lastEntry());
    }
}
