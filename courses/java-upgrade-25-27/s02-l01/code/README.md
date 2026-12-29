# s02-l01 Companion Code — Compact Source Files & Instance Main Methods (JEP 512)

> **JDK Baseline:** JDK 25 (LTS) · **Feature Stage:** STABLE (finalized in JEP 512)  
> **Reference:** https://openjdk.org/jeps/512

## Files
- `LegacyHello.java` — Traditional Java 8/17/21 baseline (runs on JDK 11–27)
- `CompactHello.java` — Final JDK 25 compact source file using `void main()` and `java.lang.IO.println`
- `CompactWithHelper.java` — Instance fields, helper method, and `args` overload
- `PitfallNoPackage.java` — Intentional compile error showing why `package` is forbidden in compact source files

## Run Locally (JDK 25)
```bash
java LegacyHello.java
java CompactHello.java
java CompactWithHelper.java "JDK 25" "JDK 27"
```

## Run via Docker (`eclipse-temurin:25-jdk`)
```bash
bash run.sh
```
