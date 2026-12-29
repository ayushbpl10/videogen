import java.time.Duration;
import java.util.concurrent.Executors;
import java.util.stream.IntStream;

public class VirtualThreadsDemo {
    public static void main(String[] args) {
        try (var executor = Executors.newVirtualThreadPerTaskExecutor()) {
            IntStream.range(0, 1000).forEach(i ->
                executor.submit(() -> {
                    Thread.sleep(Duration.ofMillis(50));
                    return i;
                })
            );
        }
        System.out.println("Completed 1000 concurrent blocking tasks on virtual threads.");
    }
}
