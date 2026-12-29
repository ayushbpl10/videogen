import java.util.ArrayList;
import java.util.List;

// Java 8 baseline: verbose class, manual batch loop, static validation helper
public class LegacyBatchService {
    private final int batchSize;

    public LegacyBatchService(int batchSize) {
        if (batchSize <= 0) {
            throw new IllegalArgumentException("batchSize must be > 0");
        }
        this.batchSize = batchSize;
    }

    public List<List<String>> partition(List<String> events) {
        List<List<String>> out = new ArrayList<>();
        for (int i = 0; i < events.size(); i += batchSize) {
            out.add(events.subList(i, Math.min(i + batchSize, events.size())));
        }
        return out;
    }

    public static void main(String[] args) {
        LegacyBatchService svc = new LegacyBatchService(2);
        List<String> events = List.of("E1", "E2", "E3", "E4", "E5");
        System.out.println("Legacy batches: " + svc.partition(events));
    }
}
