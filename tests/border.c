#if defined(__linux__) && defined(WAYLAND_EGL) && defined(LINXNU_WINIT)
#include "../wayland/egl.c"
#include <assert.h>

enum { WIDTH = 73, HEIGHT = 59, BYTES = WIDTH * HEIGHT * 4, BORDER = 0x812d };

static const char vertex[] =
    "#version 100\nattribute vec2 p; varying vec2 xy;\n"
    "void main() { gl_Position = vec4(p, 0., 1.); xy = p * 0.75 + 0.5; }\n";
static const char fragment[] =
    "#version 100\nprecision highp float; varying vec2 xy;\n"
    "uniform vec2 niri_curr_geo_size; uniform float niri_scale;\n"
    "uniform mat3 niri_curr_geo_to_prev_geo; uniform mat3 niri_curr_geo_to_next_geo;\n"
    "uniform mat3 niri_geo_to_tex_prev; uniform mat3 niri_geo_to_tex_next;\n"
    "uniform sampler2D niri_tex_prev; uniform sampler2D niri_tex_next; uniform float mixAmount;\n"
    "vec4 resize_color(vec3 coords_curr_geo, vec3 size_curr_geo) {\n"
    "    vec3 coords_tex_prev = niri_geo_to_tex_prev * coords_curr_geo;\n"
    "    vec3 coords_tex_next = niri_geo_to_tex_next * coords_curr_geo;\n"
    "    return mix(texture2D(niri_tex_prev, coords_tex_prev.st),"
    "texture2D(niri_tex_next, coords_tex_next.st), mixAmount);\n"
    "}\nvoid main() { gl_FragColor = resize_color(vec3(xy, 1.), vec3(niri_curr_geo_size, 1.)); }\n";

static void compile_stage(GLuint program, GLenum kind, const char *text, int adapted) {
    GLuint stage = glCreateShader(kind);
    if (adapted) assert(resize_shader(stage,text,(GLint)strlen(text)));
    else glShaderSource(stage,1,&text,NULL);
    glCompileShader(stage);
    GLint ok = 0;
    glGetShaderiv(stage,GL_COMPILE_STATUS,&ok);
    if (!ok) {
        char message[1024];
        glGetShaderInfoLog(stage,sizeof message,NULL,message);
        fprintf(stderr,"%s\n",message);
        abort();
    }
    glAttachShader(program,stage);
    glDeleteShader(stage);
}

static void transform(GLuint program, const char *name, float x, float y, float a, float b) {
    const GLfloat matrix[] = {x,0,0,0,y,0,a,b,1};
    glUniformMatrix3fv(glGetUniformLocation(program,name),1,GL_FALSE,matrix);
}

static void render_cases(unsigned char frames[3][BYTES], int adapted) {
    GLuint program = glCreateProgram();
    compile_stage(program,GL_VERTEX_SHADER,vertex,0);
    compile_stage(program,GL_FRAGMENT_SHADER,fragment,adapted);
    glBindAttribLocation(program,0,"p");
    glLinkProgram(program);
    GLint ok = 0;
    glGetProgramiv(program,GL_LINK_STATUS,&ok);
    assert(ok);
    glUseProgram(program);
    glUniform2f(glGetUniformLocation(program,"niri_curr_geo_size"),8,6);
    glUniform1f(glGetUniformLocation(program,"niri_scale"),1.5f);
    glUniform1i(glGetUniformLocation(program,"niri_tex_prev"),0);
    glUniform1i(glGetUniformLocation(program,"niri_tex_next"),1);
    transform(program,"niri_geo_to_tex_prev",1,1,0,0);
    transform(program,"niri_geo_to_tex_next",0.8f,1.2f,0.12f,-0.16f);
    transform(program,"niri_curr_geo_to_prev_geo",12.f/7,9.f/5,0,0);
    transform(program,"niri_curr_geo_to_next_geo",12.f/(13*0.8f),9.f/(11*1.2f),0,0);
    GLuint textures[2];
    glGenTextures(2,textures);
    for (int i = 0; i < 2; ++i) {
        int width = i ? 13 : 7, height = i ? 11 : 5;
        unsigned char pixels[13 * 11 * 4];
        for (int j = 0; j < width * height; ++j) {
            pixels[j*4] = (unsigned char)(j*19);
            pixels[j*4+1] = (unsigned char)(j*37);
            pixels[j*4+2] = (unsigned char)(j+50);
            pixels[j*4+3] = 255;
        }
        glActiveTexture(GL_TEXTURE0+i);
        glBindTexture(GL_TEXTURE_2D,textures[i]);
        glTexImage2D(GL_TEXTURE_2D,0,GL_RGBA,width,height,0,GL_RGBA,GL_UNSIGNED_BYTE,pixels);
        texture_parameter(GL_TEXTURE_2D,GL_TEXTURE_MIN_FILTER,GL_LINEAR);
        texture_parameter(GL_TEXTURE_2D,GL_TEXTURE_MAG_FILTER,GL_LINEAR);
        texture_parameter(GL_TEXTURE_2D,GL_TEXTURE_WRAP_S,BORDER);
        texture_parameter(GL_TEXTURE_2D,GL_TEXTURE_WRAP_T,BORDER);
        GLint wrap = 0;
        glGetTexParameteriv(GL_TEXTURE_2D,GL_TEXTURE_WRAP_S,&wrap);
        assert(wrap == (adapted ? GL_CLAMP_TO_EDGE : BORDER));
    }
    const GLfloat points[] = {-1,-1,3,-1,-1,3};
    glVertexAttribPointer(0,2,GL_FLOAT,0,0,points);
    glEnableVertexAttribArray(0);
    for (int i = 0; i < 3; ++i) {
        glUniform1f(glGetUniformLocation(program,"mixAmount"),0.5f*i);
        glDrawArrays(GL_TRIANGLES,0,3);
        glReadPixels(0,0,WIDTH,HEIGHT,GL_RGBA,GL_UNSIGNED_BYTE,frames[i]);
        assert(glGetError() == GL_NO_ERROR);
    }
    glDisableVertexAttribArray(0);
    glDeleteTextures(2,textures);
    glUseProgram(0);
    glDeleteProgram(program);
}

int main(void) {
    EGLDisplay dpy = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    assert(eglInitialize(dpy,NULL,NULL));
    EGLint attributes[] = {EGL_SURFACE_TYPE,EGL_PBUFFER_BIT,EGL_RENDERABLE_TYPE,EGL_OPENGL_ES2_BIT,
        EGL_RED_SIZE,8,EGL_GREEN_SIZE,8,EGL_BLUE_SIZE,8,EGL_ALPHA_SIZE,8,EGL_NONE};
    EGLint dimensions[] = {EGL_WIDTH,WIDTH,EGL_HEIGHT,HEIGHT,EGL_NONE};
    EGLint version[] = {EGL_CONTEXT_CLIENT_VERSION,2,EGL_NONE};
    EGLConfig format;
    EGLint count;
    assert(eglChooseConfig(dpy,attributes,&format,1,&count) && count);
    EGLSurface target = eglCreatePbufferSurface(dpy,format,dimensions);
    EGLContext ctx = eglCreateContext(dpy,format,EGL_NO_CONTEXT,version);
    assert(target && ctx && eglMakeCurrent(dpy,target,target,ctx));
    native_shader = glShaderSource;
    native_parameter = glTexParameteri;
    get_context = eglGetCurrentContext;
    gl_string = glGetString;
    assert(native_border());
    assert(!resize_shader(0,vertex,sizeof vertex-1) && !resize_shader(0,fragment,100));
    unsigned char reference[3][BYTES], result[3][BYTES];
    glDisable(GL_DITHER);
    render_cases(reference,0);
    render_cases(result,1);
    int maximum = 0, edges = 0;
    for (int n = 0; n < 3; ++n) {
        for (int i = 0; i < BYTES; ++i) {
            int delta = abs(reference[n][i] - result[n][i]);
            if (maximum < delta) maximum = delta;
            if (i % 4 == 3 && reference[n][i] && reference[n][i] < 255) ++edges;
        }
    }
    printf("Resize comparison %d pixels, %d partial alpha, maximum channel difference %d\n",
           WIDTH*HEIGHT*3,edges,maximum);
    assert(edges > 100 && maximum <= 2);
    assert(eglMakeCurrent(dpy,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT));
    assert(eglDestroyContext(dpy,ctx) && eglDestroySurface(dpy,target) && eglTerminate(dpy));
}
#endif
