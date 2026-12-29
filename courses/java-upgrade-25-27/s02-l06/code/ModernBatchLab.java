// JDK 25 LTS Refactor: JEP 512 (compact source + instance main + IO),
// JEP 485 (Stream Gatherers), and JEP 513 (flexible constructor body).
// Nested classes declared inside a compact source file are members of the implicit class.
static class BaseBatcher {
    final int batchSize;
    BaseBatcher(int batchSize) { this.batchSize = batchSize; }
}

static class ModernBatcher extends BaseBatcher {
    final String name;
    ModernBatcher(String name, int batchSize) {
        if (batchSize <= 0) throw new IllegalArgumentException("batchSize must be > 0");
        this.name = (name == null || name.isBlank()) ? "default" : name.strip();
        super(batchSize);
    }
    List<List<String>> partition(List<String> events) {
        return events.stream().gather(Gatherers.windowFixed(batchSize)).toList();
    }
}

void main() {
    var svc = new ModernBatcher("  ingest  ", 2);
    var events = List.of("E1", "E2", "E3", "E4", "E5");
    IO.println(svc.name + " batches: " + svc.partition(events));
}
