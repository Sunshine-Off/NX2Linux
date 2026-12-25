#version 450

layout(binding = 160) uniform sampler2D image;
layout(location = 0) in vec3 color;
layout(location = 0) out vec4 output_color;

void main() {
    output_color = texture(image, vec2(0.5)) + 0.0 * vec4(color, 0.0);
}
