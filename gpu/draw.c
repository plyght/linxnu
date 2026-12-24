#include "draw.h"
#include <EGL/egl.h>
#include <GLES2/gl2.h>

static GLuint shader(GLenum type, const char *source) {
    GLuint id = glCreateShader(type);
    glShaderSource(id, 1, &source, 0);
    glCompileShader(id);
    GLint ok = 0;
    glGetShaderiv(id, GL_COMPILE_STATUS, &ok);
    if (ok) return id;
    glDeleteShader(id);
    return 0;
}

static int paint(unsigned char *pixels, char *renderer) {
    const unsigned char *name = glGetString(GL_RENDERER);
    if (!name) return 10;
    unsigned i = 0;
    while (i < RENDERER-1 && name[i]) {
        renderer[i] = (char)name[i];
        ++i;
    }
    renderer[i] = 0;
    GLuint vs = shader(GL_VERTEX_SHADER,
        "attribute vec2 pos; uniform vec2 pan;"
        "void main(){gl_Position=vec4(pos+pan,0.0,1.0);}");
    GLuint fs = shader(GL_FRAGMENT_SHADER,
        "precision mediump float; uniform vec3 color;"
        "void main(){gl_FragColor=vec4(color,1.0);}");
    if (!vs || !fs) return 11;
    GLuint program = glCreateProgram();
    glAttachShader(program, vs);
    glAttachShader(program, fs);
    glBindAttribLocation(program, 0, "pos");
    glLinkProgram(program);
    glDeleteShader(vs);
    glDeleteShader(fs);
    GLint ok = 0;
    glGetProgramiv(program, GL_LINK_STATUS, &ok);
    if (!ok) return 12;
    GLint pan = glGetUniformLocation(program, "pan");
    GLint color = glGetUniformLocation(program, "color");
    if (pan < 0 || color < 0) return 13;
    static const GLfloat vertices[] = {-0.75f,-0.75f,0.75f,-0.75f,0,0.75f};
    GLuint buffer = 0;
    glGenBuffers(1, &buffer);
    glBindBuffer(GL_ARRAY_BUFFER, buffer);
    glBufferData(GL_ARRAY_BUFFER, sizeof vertices, vertices, GL_STATIC_DRAW);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, 0);
    glEnableVertexAttribArray(0);
    glUseProgram(program);
    glDisable(GL_DITHER);
    glViewport(0, 0, WIDTH, HEIGHT);
    glClearColor(0, 0, 1, 1);
    for (int frame = 0; frame < COUNT; ++frame) {
        glClear(GL_COLOR_BUFFER_BIT);
        glUniform2f(pan, (frame-1)*0.125f, 0);
        glUniform3f(color, frame != 1, frame != 0, 0);
        glDrawArrays(GL_TRIANGLES, 0, 3);
        glReadPixels(0, 0, WIDTH, HEIGHT, GL_RGBA, GL_UNSIGNED_BYTE, pixels+frame*BYTES);
        if (glGetError() != GL_NO_ERROR) return 14;
    }
    glFinish();
    glDeleteBuffers(1, &buffer);
    glUseProgram(0);
    glDeleteProgram(program);
    return glGetError() == GL_NO_ERROR ? 0 : 15;
}

int linux_draw(unsigned char *pixels, char *renderer) {
    EGLDisplay display = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    if (display == EGL_NO_DISPLAY) return 1;
    if (!eglInitialize(display, 0, 0)) return 2;
    if (!eglBindAPI(EGL_OPENGL_ES_API)) return 3;
    const EGLint settings[] = {
        EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8, EGL_NONE
    };
    EGLConfig config;
    EGLint count = 0;
    if (!eglChooseConfig(display, settings, &config, 1, &count) || count != 1) return 4;
    const EGLint version[] = {EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE};
    EGLContext context = eglCreateContext(display, config, EGL_NO_CONTEXT, version);
    if (context == EGL_NO_CONTEXT) return 5;
    const EGLint bounds[] = {EGL_WIDTH, WIDTH, EGL_HEIGHT, HEIGHT, EGL_NONE};
    EGLSurface surface = eglCreatePbufferSurface(display, config, bounds);
    if (surface == EGL_NO_SURFACE) return 6;
    if (!eglMakeCurrent(display, surface, surface, context)) return 7;
    int status = paint(pixels, renderer);
    if (!eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT) ||
        !eglDestroySurface(display, surface) || !eglDestroyContext(display, context) ||
        !eglTerminate(display)) return 8;
    return status;
}
