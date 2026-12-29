// JDK 27 (JEP 531, 3rd Preview, --enable-preview)
// Note: renamed from Stable Values (JDK 25 JEP 502) -> Lazy Constants!
import java.lang.invoke.LazyConstant;
import java.util.List;

public class LazyConstantsDemo {
    private static final LazyConstant<String> CONFIG =
        LazyConstant.of(() -> "loaded-config-v2");

    private static final List<Integer> SQUARES =
        List.ofLazy(5, i -> i * i);

    public static void main(String[] args) {
        System.out.println("Config: " + CONFIG.get());
        System.out.println("Square(4): " + SQUARES.get(4));
    }
}
