// INTENTIONAL PITFALL — This file does NOT compile on JDK 25.
// Rule: A compact source file lives in the unnamed package and cannot declare `package`.
// Fix: Either remove the package statement OR wrap members in an explicit class declaration.
package com.example.demo;

void main() {
    IO.println("This fails compilation!");
}
