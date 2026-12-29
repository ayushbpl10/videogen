import java.util.List;
import java.util.stream.Gatherer;
import java.util.stream.Gatherers;
import java.util.stream.Stream;

public class StreamGatherersDemo {
    // Custom sequential Gatherer: deduplicate ONLY consecutive equal elements
    static <T> Gatherer<T, ?, T> distinctConsecutive() {
        class State { T prev; boolean hasPrev; }
        return Gatherer.ofSequential(
            State::new,
            (state, element, downstream) -> {
                if (!state.hasPrev || !java.util.Objects.equals(state.prev, element)) {
                    state.prev = element;
                    state.hasPrev = true;
                    return downstream.push(element);
                }
                return true;
            }
        );
    }

    public static void main(String[] args) {
        var batches = Stream.of(1, 2, 3, 4, 5, 6, 7)
            .gather(Gatherers.windowFixed(3))
            .toList();
        var sliding = Stream.of(10, 20, 30, 40)
            .gather(Gatherers.windowSliding(2))
            .toList();
        var runningSum = Stream.of(1, 2, 3, 4)
            .gather(Gatherers.scan(() -> 0, Integer::sum))
            .toList();
        var deduped = Stream.of("OK", "OK", "ERR", "ERR", "OK")
            .gather(distinctConsecutive())
            .toList();

        System.out.println("windowFixed: " + batches);
        System.out.println("windowSliding: " + sliding);
        System.out.println("scan: " + runningSum);
        System.out.println("distinctConsecutive: " + deduped);
    }
}
