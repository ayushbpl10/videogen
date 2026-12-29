import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;

public class Http3ClientDemo {
    public static void main(String[] args) throws Exception {
        // JDK 26+ (JEP 517): native HTTP/3 over QUIC with automatic fallback to HTTP/2 / HTTP/1.1
        try (var client = HttpClient.newBuilder()
                .version(HttpClient.Version.HTTP_3)
                .build()) {
            var request = HttpRequest.newBuilder()
                    .uri(URI.create("https://openjdk.org/"))
                    .version(HttpClient.Version.HTTP_3)
                    .GET()
                    .build();
            var response = client.send(request, HttpResponse.BodyHandlers.discarding());
            System.out.println("Status=" + response.statusCode() + ", negotiated=" + response.version());
        }
    }
}
