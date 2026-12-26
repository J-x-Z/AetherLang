/* Independent benchmark only. All parameters are public fixture doubles. */
struct batch {
    int count;
    double x[32], p[16], z[48];
};
void infer(const double weights[13], struct batch *job);
