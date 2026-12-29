/// # Greeting Utility (JEP 467 Markdown Javadoc)
///
/// Formats a greeting message using clean **CommonMark** syntax
/// instead of legacy HTML `<p>` and `<code>` tags.
///
/// Example:
/// ```java
/// var msg = Greeter.greet("Java 25");
/// ```
///
/// @param name target recipient
/// @return formatted greeting line
public class Greeter {
    public static String greet(String name) {
        return "Hello from multi-file source launcher, " + name + "!";
    }
}
