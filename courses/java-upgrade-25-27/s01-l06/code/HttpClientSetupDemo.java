import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.time.Duration;

public class HttpClientSetupDemo {
    public static void main(String[] args) {
        // JDK 21+: HttpClient implements AutoCloseable (try-with-resources ready!)
        try (var client = HttpClient.newBuilder()
                .version(HttpClient.Version.HTTP_2)
                .connectTimeout(Duration.ofSeconds(5))
                .build()) {
            var request = HttpRequest.newBuilder()
                    .uri(URI.create("https://openjdk.org/projects/jdk/25/"))
                    .timeout(Duration.ofSeconds(10))
                    .GET()
                    .build();
            System.out.println("Prepared request: " + request.method() + " " + request.uri() + " (" + client.version() + ")");
        }
    }
}
